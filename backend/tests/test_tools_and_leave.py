import random

import pytest

from app import db, leave
from app.rag import retrieval as rag
from app.rag.retrieval import to_vector_literal
from app.tools import TurnContext, execute


def checks(req):
    return {c["check"]: c["ok"] for c in req["checks"]}


def test_rahul_request_fails_balance_and_cl_rule(ids):
    ctx = TurnContext(manager_id=ids["Karthik Reddy"])
    result, payload = execute("get_leave_request", {"employee_name": "Rahul"}, ctx)
    req = result["requests"][0]
    assert req["leave_type_code"] == "CL" and req["days"] == 6
    assert checks(req) == {"balance": False, "max_consecutive_days": False}


def test_priya_request_passes(ids):
    ctx = TurnContext(manager_id=ids["Karthik Reddy"])
    result, _ = execute("get_leave_request", {"employee_name": "priya"}, ctx)
    assert all(checks(result["requests"][0]).values())


def test_cannot_see_other_managers_requests(ids):
    ctx = TurnContext(manager_id=ids["Sneha Kulkarni"])
    result, _ = execute("get_leave_request", {"employee_name": "Rahul"}, ctx)
    assert "error" in result


def test_make_chart(ids):
    ctx = TurnContext(manager_id=ids["Karthik Reddy"])
    q = ("SELECT d.name AS department, SUM(lr.days) AS days FROM leave_requests lr "
         "JOIN employees e ON e.id = lr.employee_id JOIN departments d ON d.id = e.department_id "
         "WHERE lr.status = 'approved' GROUP BY 1 ORDER BY 2 DESC")
    result, chart = execute("make_chart", {"query": q, "chart_type": "bar", "x": "department",
                                           "y": "days", "title": "Leave by department"}, ctx)
    assert result["points"] == 6 and chart["type"] == "bar"
    assert isinstance(chart["data"][0]["days"], float)
    bad, _ = execute("make_chart", {"query": q, "chart_type": "bar", "x": "dept", "y": "days",
                                    "title": "t"}, ctx)
    assert "department" in bad["error"]          # tells the model the real column names


def test_search_documents_without_docs(ids, clean_docs):
    result, _ = execute("search_documents", {"query": "sick leave"}, TurnContext(ids["Karthik Reddy"]))
    assert result["results"] == [] and "note" in result


def test_search_documents_with_vectors(ids, monkeypatch, clean_docs):
    """pgvector query + citation numbering, with a fake embedding function."""
    def fake_vec(text):
        rnd = random.Random(text.split()[0])
        return [rnd.random() for _ in range(768)]
    with db.rw().connection() as conn:
        doc = conn.execute(
            "INSERT INTO documents (filename, title, storage_path, status) "
            "VALUES ('leave.md', 'Leave Policy', '/x', 'ready') RETURNING id").fetchone()["id"]
        for i, text in enumerate(["sick leave is 12 days", "casual leave max 3 days"]):
            conn.execute("INSERT INTO document_chunks (document_id, chunk_index, page, content, embedding) "
                         "VALUES (%s, %s, 1, %s, %s::vector)", (doc, i, text, to_vector_literal(fake_vec(text))))
    monkeypatch.setattr(rag, "embed_query", fake_vec)
    ctx = TurnContext(ids["Karthik Reddy"])
    result, _ = execute("search_documents", {"query": "sick leave days"}, ctx)
    assert result["results"][0]["ref"] == "[1]"
    assert "sick leave" in result["results"][0]["text"]        # same first word -> nearest
    assert ctx.citations[0]["title"] == "Leave Policy"
    with db.rw().connection() as conn:
        conn.execute("DELETE FROM documents WHERE id = %s", (doc,))


def _status(req_id):
    with db.rw().connection() as conn:
        return conn.execute("SELECT status FROM leave_requests WHERE id=%s", (req_id,)).fetchone()["status"]


def _el_used(emp_id):
    with db.rw().connection() as conn:
        return conn.execute("SELECT used FROM leave_balance_summary WHERE employee_id=%s AND "
                            "leave_type_code='EL' AND year=2026", (emp_id,)).fetchone()["used"]


def test_propose_then_confirm_priya(ids):
    karthik = ids["Karthik Reddy"]
    before = _el_used(ids["Priya Nair"])
    ctx = TurnContext(karthik)
    result, card = execute("propose_leave_decision", {"decision": "approve", "employee_name": "Priya"}, ctx)
    assert result["warnings"] == [] and card["status"] == "proposed"
    req_id = card["request"]["id"]
    assert _status(req_id) == "pending"                       # nothing applied yet
    with pytest.raises(leave.LeaveError):                      # someone else can't confirm it
        leave.resolve_action(card["action_id"], ids["Sneha Kulkarni"], True)
    out = leave.resolve_action(card["action_id"], karthik, True)
    assert out["new_status"] == "approved" and _status(req_id) == "approved"
    assert _el_used(ids["Priya Nair"]) == before + 3
    with pytest.raises(leave.LeaveError):                      # can't confirm twice
        leave.resolve_action(card["action_id"], karthik, True)


def test_dismiss_and_direct_reject(ids):
    karthik = ids["Karthik Reddy"]
    _, card = execute("propose_leave_decision", {"decision": "reject", "employee_name": "Rahul",
                                                 "note": "CL is max 3 days"}, TurnContext(karthik))
    assert leave.resolve_action(card["action_id"], karthik, False)["status"] == "dismissed"
    req_id = card["request"]["id"]
    assert _status(req_id) == "pending"
    out = leave.decide_directly(req_id, karthik, "reject", "Please use EL for the extra days")
    assert out["new_status"] == "rejected"
    with pytest.raises(leave.LeaveError):
        leave.decide_directly(req_id, karthik, "approve", None)


def test_propose_ambiguous_or_missing(ids):
    result, _ = execute("propose_leave_decision", {"decision": "approve", "employee_name": "Nobody"},
                        TurnContext(ids["Karthik Reddy"]))
    assert "No pending" in result["error"]
    result, _ = execute("propose_leave_decision", {"decision": "maybe", "employee_name": "x"},
                        TurnContext(ids["Karthik Reddy"]))
    assert "error" in result


def test_unknown_tool(ids):
    result, _ = execute("drop_tables", {}, TurnContext(ids["Karthik Reddy"]))
    assert "Unknown tool" in result["error"]
