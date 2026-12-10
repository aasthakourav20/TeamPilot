"""Leave-request logic used by the agent tools and the approval endpoints.

The agent can only *propose* a decision (a row in pending_actions). The decision is
applied when the manager confirms it in the UI — see resolve_action().
"""

from __future__ import annotations

import datetime as dt
import json
import uuid

from .db import jsonable, rw

ACTION_TTL = dt.timedelta(hours=1)

REQUEST_SELECT = """
SELECT lr.id, lr.employee_id, e.full_name AS employee, e.job_title, lt.code AS leave_type_code,
       lt.name AS leave_type, lt.max_consecutive_days, lr.start_date, lr.end_date, lr.days,
       lr.reason, lr.status, lr.applied_at, lr.approver_id, lr.decided_at, lr.decision_note
FROM leave_requests lr
JOIN employees e    ON e.id = lr.employee_id
JOIN leave_types lt ON lt.id = lr.leave_type_id
"""


class LeaveError(ValueError):
    """A leave rule or permission problem (not found, not the approver, already decided).

    The API returns it as HTTP 409; a tool hands it to the model as an error.
    """
    pass


def manager_info(manager_id: int) -> dict | None:
    """Manager's name, title, department and active direct reports; None if unknown."""
    with rw().connection() as conn:
        mgr = conn.execute(
            """SELECT e.id, e.full_name, e.job_title, d.name AS department
               FROM employees e JOIN departments d ON d.id = e.department_id
               WHERE e.id = %s""", (manager_id,)).fetchone()
        if not mgr:
            return None
        mgr["team"] = conn.execute(
            "SELECT id, full_name, job_title FROM employees WHERE manager_id = %s AND is_active "
            "ORDER BY full_name", (manager_id,)).fetchall()
    return mgr


def list_managers() -> list[dict]:
    """Everyone with at least one active report, with team size and pending count."""
    with rw().connection() as conn:
        return conn.execute(
            """SELECT m.id, m.full_name, m.job_title, d.name AS department, count(e.id) AS team_size,
                      (SELECT count(*) FROM leave_requests lr
                       WHERE lr.approver_id = m.id AND lr.status = 'pending') AS pending
               FROM employees m
               JOIN employees e   ON e.manager_id = m.id AND e.is_active
               JOIN departments d ON d.id = m.department_id
               GROUP BY m.id, d.name ORDER BY d.name, m.full_name""").fetchall()


def pending_for_manager(manager_id: int) -> list[dict]:
    """Pending requests this manager approves, each with checks and team overlap."""
    with rw().connection() as conn:
        rows = conn.execute(
            REQUEST_SELECT + " WHERE lr.approver_id = %s AND lr.status = 'pending' "
            "ORDER BY lr.start_date, lr.id", (manager_id,)).fetchall()
        return [jsonable(_with_context(conn, r)) for r in rows]


def find_requests(manager_id: int, request_id: int | None = None,
                  employee_name: str | None = None, status: str | None = "pending") -> list[dict]:
    """Requests this manager is the approver for, by id and/or (partial) employee name."""
    where, params = ["lr.approver_id = %s"], [manager_id]
    if request_id:
        where.append("lr.id = %s")
        params.append(int(request_id))
    if employee_name:
        where.append("e.full_name ILIKE %s")
        params.append(f"%{employee_name.strip()}%")
    if status:
        where.append("lr.status = %s")
        params.append(status)
    with rw().connection() as conn:
        return conn.execute(REQUEST_SELECT + " WHERE " + " AND ".join(where) +
                            " ORDER BY lr.start_date LIMIT 10", params).fetchall()


def _with_context(conn, req: dict) -> dict:
    """Add balance, rule checks and team overlap to a request row."""
    year = req["start_date"].year
    bal = conn.execute(
        """SELECT allotted, carried_forward, used, remaining, pending, available
           FROM leave_balance_summary
           WHERE employee_id = %s AND year = %s AND leave_type_code = %s""",
        (req["employee_id"], year, req["leave_type_code"])).fetchone()
    checks = []
    if bal:
        # Days still free for THIS request = remaining minus other pending requests.
        other_pending = bal["pending"] - (req["days"] if req["status"] == "pending" else 0)
        free = bal["remaining"] - other_pending
        checks.append({
            "check": "balance", "ok": free >= req["days"],
            "detail": f"{req['leave_type_code']} {year}: {free} day(s) free for this request "
                      f"(remaining {bal['remaining']}, other pending {other_pending}); "
                      f"requested {req['days']}."})
    elif req["leave_type_code"] != "LOP":
        checks.append({"check": "balance", "ok": False,
                       "detail": f"No {req['leave_type_code']} balance for {year}."})
    else:
        checks.append({"check": "balance", "ok": True, "detail": "Unpaid leave: no balance needed."})
    mcd = req.get("max_consecutive_days")
    if mcd is not None:
        checks.append({
            "check": "max_consecutive_days", "ok": req["days"] <= mcd,
            "detail": f"{req['leave_type']} allows at most {mcd} consecutive working day(s); "
                      f"requested {req['days']}."})
    overlap = conn.execute(
        """SELECT e.full_name, lr.start_date, lr.end_date, lr.status
           FROM leave_requests lr JOIN employees e ON e.id = lr.employee_id
           WHERE e.manager_id = (SELECT manager_id FROM employees WHERE id = %s)
             AND lr.employee_id <> %s AND lr.status IN ('approved', 'pending')
             AND lr.start_date <= %s AND lr.end_date >= %s
           ORDER BY lr.start_date""",
        (req["employee_id"], req["employee_id"], req["end_date"], req["start_date"])).fetchall()
    return {**req, "balance": bal, "checks": checks, "team_overlap": overlap}


def request_details(manager_id: int, request_id=None, employee_name=None) -> dict:
    """Requests matching an id or name for this manager, with their checks.

    Pending ones are preferred; at most 5 are returned.
    """
    matches = find_requests(manager_id, request_id, employee_name, status=None)
    if not matches:
        raise LeaveError("No leave request found for you to approve with that id/name.")
    pending = [m for m in matches if m["status"] == "pending"]
    chosen = pending or matches
    with rw().connection() as conn:
        return jsonable({"requests": [_with_context(conn, r) for r in chosen[:5]]})


# --------------------------------------------------------------------------
# Propose / confirm (human in the loop)
# --------------------------------------------------------------------------
def propose_decision(manager_id: int, decision: str, request_id=None, employee_name=None,
                     note: str | None = None) -> dict:
    """Prepare, but don't apply, an approve/reject decision.

    Saves a pending_actions row and returns a card for the UI. Nothing changes
    until the manager confirms it through resolve_action(). Raises LeaveError
    unless exactly one pending request matches.
    """
    decision = decision.lower().strip()
    if decision not in ("approve", "reject"):
        raise LeaveError("decision must be 'approve' or 'reject'.")
    matches = find_requests(manager_id, request_id, employee_name, status="pending")
    if not matches:
        raise LeaveError("No pending leave request awaiting your approval matches that.")
    if len(matches) > 1:
        options = [f"#{m['id']} {m['employee']} {m['leave_type_code']} {m['start_date']}..{m['end_date']}"
                   for m in matches]
        raise LeaveError("More than one pending request matches; ask which one: " + "; ".join(options))
    req = matches[0]
    action_id = uuid.uuid4()
    with rw().connection() as conn:
        ctx = _with_context(conn, req)
        conn.execute(
            """INSERT INTO pending_actions (id, action_type, leave_request_id, manager_id, note)
               VALUES (%s, %s, %s, %s, %s)""",
            (action_id, f"{decision}_leave", req["id"], manager_id, note))
    return jsonable({"action_id": str(action_id), "decision": decision, "note": note,
                     "status": "proposed", "request": ctx})


def resolve_action(action_id: str, manager_id: int, confirm: bool) -> dict:
    """Confirm or dismiss a proposed action; confirming applies the decision.

    The action row is locked (FOR UPDATE), so a double click can't apply it
    twice. Proposals older than ACTION_TTL expire instead.
    """
    with rw().connection() as conn, conn.transaction():
        act = conn.execute(
            "SELECT * FROM pending_actions WHERE id = %s FOR UPDATE", (action_id,)).fetchone()
        if not act or act["manager_id"] != manager_id:
            raise LeaveError("Action not found.")
        if act["status"] != "proposed":
            raise LeaveError(f"This action was already {act['status']}.")
        if not confirm:
            conn.execute("UPDATE pending_actions SET status='dismissed', resolved_at=now() WHERE id=%s",
                         (action_id,))
            return {"action_id": action_id, "status": "dismissed"}
        if act["created_at"] < dt.datetime.now(dt.timezone.utc) - ACTION_TTL:
            conn.execute("UPDATE pending_actions SET status='expired', resolved_at=now() WHERE id=%s",
                         (action_id,))
            raise LeaveError("This proposal expired. Ask the assistant again.")
        decision = "approve" if act["action_type"] == "approve_leave" else "reject"
        result = _decide(conn, act["leave_request_id"], manager_id, decision, act["note"])
        conn.execute("UPDATE pending_actions SET status='confirmed', resolved_at=now() WHERE id=%s",
                     (action_id,))
    return {"action_id": action_id, "status": "confirmed", **result}


def decide_directly(request_id: int, manager_id: int, decision: str, note: str | None) -> dict:
    """Approve/Reject buttons in the Pending approvals panel (no agent involved)."""
    if decision not in ("approve", "reject"):
        raise LeaveError("decision must be 'approve' or 'reject'.")
    with rw().connection() as conn, conn.transaction():
        return _decide(conn, request_id, manager_id, decision, note)


def _decide(conn, request_id: int, manager_id: int, decision: str, note: str | None) -> dict:
    """Apply a decision inside the caller's transaction.

    Checks approver and status, updates the request, and on approval deducts the
    balance and marks attendance as leave. Then tells open UIs via pg_notify.
    """
    req = conn.execute(
        "SELECT * FROM leave_requests WHERE id = %s FOR UPDATE", (request_id,)).fetchone()
    if not req or req["approver_id"] != manager_id:
        raise LeaveError("You are not the approver for this request.")
    if req["status"] != "pending":
        raise LeaveError(f"Request #{request_id} is already {req['status']}.")
    status = "approved" if decision == "approve" else "rejected"
    conn.execute(
        """UPDATE leave_requests SET status = %s, decided_at = now(), decision_note = %s
           WHERE id = %s""", (status, note, request_id))
    if status == "approved":
        conn.execute(
            """UPDATE leave_balances SET used = used + %s
               WHERE employee_id = %s AND leave_type_id = %s AND year = %s""",
            (req["days"], req["employee_id"], req["leave_type_id"], req["start_date"].year))
        # Attendance already recorded for these dates becomes leave.
        conn.execute(
            """UPDATE attendance SET status = CASE WHEN %s = 0.5 THEN 'half_day' ELSE 'on_leave' END,
                      leave_request_id = %s,
                      check_in = CASE WHEN %s = 0.5 THEN check_in END, check_out = NULL
               WHERE employee_id = %s AND date BETWEEN %s AND %s""",
            (req["days"], request_id, req["days"], req["employee_id"],
             req["start_date"], req["end_date"]))
    conn.execute("SELECT pg_notify('hr_events', %s)", (json.dumps({
        "event": "leave_request_decided", "id": request_id, "status": status,
        "approver_id": manager_id}),))
    emp = conn.execute("SELECT full_name FROM employees WHERE id = %s",
                       (req["employee_id"],)).fetchone()["full_name"]
    return {"request_id": request_id, "employee": emp, "new_status": status}
