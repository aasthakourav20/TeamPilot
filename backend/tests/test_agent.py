import json

from app.rag import retrieval as rag
from app.agent import run_agent, run_agent_collect
from conftest import ScriptedLLM, say, tool_call


def events(q, mgr, llm, history=None):
    return list(run_agent(q, mgr, history, llm))


def test_pending_approvals_via_sql(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([
        tool_call("run_sql", query=f"SELECT e.full_name, lr.days FROM leave_requests lr JOIN employees e "
                                   f"ON e.id = lr.employee_id WHERE lr.approver_id = {k} AND lr.status='pending'"),
        say("Two requests: Priya and Rahul."),
    ])
    out = run_agent_collect("Which leave requests are pending my approval?", k, llm=llm)
    assert out["answer"] == "Two requests: Priya and Rahul." and out["error"] is None
    result = out["steps"][1]["data"]
    assert {r["full_name"] for r in result["rows"]} >= {"Priya Nair", "Rahul Sharma"}
    assert "sql" in result                                    # UI can show the SQL
    # The system prompt names the manager and their team.
    system = llm.calls[0]["messages"][0]["content"]
    assert "Karthik Reddy" in system and "Rahul Sharma" in system and f"approver_id = {k}" in system


def test_self_fixes_sql_error(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([
        tool_call("run_sql", query="SELECT name FROM employees WHERE manager_id = %d" % k),
        lambda msgs: (
            tool_call("run_sql", query="SELECT full_name FROM employees WHERE manager_id = %d" % k)
            if "full_name" in msgs[-1]["content"] else say("gave up")),   # it saw the hint
        say("Your team has 6 people."),
    ])
    out = run_agent_collect("Who is in my team?", k, llm=llm)
    oks = [s["ok"] for s in out["steps"] if s["type"] == "tool_result"]
    assert oks == [False, True] and out["answer"] == "Your team has 6 people."


def test_tool_call_written_as_text_is_understood(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([
        say('<tool_call>{"name": "get_leave_request", "arguments": {"employee_name": "Rahul"}}</tool_call>'),
        say("Rahul's request breaks the 3-day rule."),
    ])
    evs = events("Check Rahul's leave", k, llm)
    assert [e["name"] for e in evs if e["type"] == "tool_call"] == ["get_leave_request"]


def test_policy_and_balance_question_with_citations(ids, monkeypatch):
    k = ids["Karthik Reddy"]
    monkeypatch.setattr(rag, "search", lambda q, k=None: [
        {"document_id": 1, "title": "Leave Policy", "filename": "leave.md", "page": 2,
         "section": "Casual Leave", "chunk_index": 3, "score": 0.81,
         "content": "Casual leave cannot exceed 3 consecutive working days."}])
    llm = ScriptedLLM([
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "get_leave_request", "arguments": {"employee_name": "Rahul"}}},
            {"function": {"name": "search_documents", "arguments": json.dumps({"query": "casual leave limit"})}},
        ]},
        say("No. CL is capped at 3 consecutive days [1], and he has only 4 CL left."),
    ])
    out = run_agent_collect("Rahul has asked for 6 days of casual leave. Does that follow policy, "
                            "and does he have enough balance?", k, llm=llm)
    assert out["citations"][0]["title"] == "Leave Policy" and out["citations"][0]["n"] == 1
    tool_msgs = [m for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert '"balance", "ok": false' in tool_msgs[0]["content"]


def test_approve_creates_action_not_decision(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([tool_call("propose_leave_decision", decision="approve", employee_name="Priya"),
                       say("Ready. Click Confirm to approve Priya's leave.")])
    out = run_agent_collect("Approve Priya's leave", k, llm=llm)
    action = out["actions"][0]
    assert action["decision"] == "approve" and action["request"]["employee"] == "Priya Nair"
    assert action["request"]["status"] == "pending"


def test_chart_event(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([
        tool_call("make_chart", chart_type="bar", x="department", y="leave_days", title="Leave this month",
                  query="SELECT d.name AS department, count(*) AS leave_days FROM attendance a "
                        "JOIN employees e ON e.id=a.employee_id JOIN departments d ON d.id=e.department_id "
                        "WHERE a.status='on_leave' AND a.date >= date_trunc('month', current_date) GROUP BY 1"),
        say("Engineering took the most leave."),
    ])
    out = run_agent_collect("Show leave taken per department this month as a chart.", k, llm=llm)
    assert out["charts"] and out["charts"][0]["x"] == "department"


def test_repeated_call_and_step_limit(ids):
    k = ids["Karthik Reddy"]
    loop = tool_call("run_sql", query="SELECT 1 AS one")
    llm = ScriptedLLM([loop] * 8 + [say("Final answer after the limit.")])
    out = run_agent_collect("loop forever", k, llm=llm)
    assert out["answer"] == "Final answer after the limit."
    assert llm.calls[-1]["tools"] is None                    # last call forced an answer
    repeated = [s for s in out["steps"] if s["type"] == "tool_result" and s["data"].get("repeated")]
    assert len(repeated) == 7


def test_history_is_passed(ids):
    k = ids["Karthik Reddy"]
    llm = ScriptedLLM([say("Rahul.")])
    run_agent_collect("And whose is longer?", k, history=[
        {"role": "user", "content": "Who asked for leave?"},
        {"role": "assistant", "content": "Priya and Rahul."}], llm=llm)
    roles = [m["role"] for m in llm.calls[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_unknown_manager():
    evs = events("hi", 99999, ScriptedLLM([]))
    assert evs[0]["type"] == "error"
