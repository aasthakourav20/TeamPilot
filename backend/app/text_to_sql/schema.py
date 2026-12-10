"""Compact description of the HR schema for the model's system prompt and error hints.

Kept short on purpose: a 3B model does better with one dense block than with a
schema-lookup tool it has to remember to call.
"""

TABLES = {
    "departments": "id, code, name, head_id→employees.id",
    "employees": ("id, emp_code, full_name, email, gender('F'|'M'), job_title, department_id→departments.id, "
                  "manager_id→employees.id (NULL for CEO), hire_date, location, is_active"),
    "leave_types": ("id, code('CL','SL','EL','ML','PL','LOP'), name, annual_quota, max_carry_forward, "
                    "max_consecutive_days, is_paid"),
    "leave_balances": "employee_id, leave_type_id, year, allotted, carried_forward, used",
    "leave_balance_summary": ("VIEW: employee_id, full_name, year, leave_type_code, leave_type, allotted, "
                              "carried_forward, used, remaining (before pending), pending, available (after pending)"),
    "leave_requests": ("id, employee_id, leave_type_id, start_date, end_date, days (working days), reason, "
                       "status('pending'|'approved'|'rejected'|'cancelled'), approver_id→employees.id, "
                       "applied_at, decided_at, decision_note"),
    "attendance": ("employee_id, date, status('present'|'wfh'|'absent'|'on_leave'|'half_day'), "
                   "check_in, check_out, leave_request_id. One row per employee per working day"),
    "holidays": "date, name",
}

NOTES = """\
- Function reports_of(manager_id, direct_only DEFAULT true) returns employee ids: direct reports, or the whole org below with false.
- Requests to approve: leave_requests.approver_id = <manager id>.
- Join leave_types for the code/name of a leave; join employees for names. Match names with ILIKE '%name%'.
- Leave days taken: SUM(leave_requests.days) of approved requests, or count attendance rows with status 'on_leave' (+0.5 per 'half_day').
- Absent this week: attendance.date >= date_trunc('week', current_date) AND status = 'absent' (unplanned) or 'on_leave'.
- Balance questions: use leave_balance_summary for the current year (EXTRACT(YEAR FROM current_date))."""


def schema_text() -> str:
    """The schema block for the system prompt: one line per table, then usage notes."""
    lines = [f"- {t}({cols})" for t, cols in TABLES.items()]
    return "Tables:\n" + "\n".join(lines) + "\nNotes:\n" + NOTES


def tables_hint(sql: str) -> str:
    """Column lists for the tables a failing query mentions (helps the model fix it)."""
    low = sql.lower()
    hits = [f"{t}({c})" for t, c in TABLES.items() if t in low]
    return "Columns: " + "; ".join(hits) if hits else schema_text()
