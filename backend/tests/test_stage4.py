"""Stage 4: team/org scoping, conversation memory, live events, error handling."""

import threading
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import agent, leave, main
from app.config import settings
from app.text_to_sql.sql_tool import run_readonly_sql
from conftest import ScriptedLLM, say, tool_call


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def count(sql):
    r = run_readonly_sql(sql)
    assert r.error is None, r.error
    return r.rows[0]["n"]


def test_reports_of_team_and_org(ids):
    k, a, ceo = ids["Karthik Reddy"], ids["Ananya Iyer"], ids["Vikram Rao"]
    assert count(f"SELECT count(*) AS n FROM reports_of({k})") == 6
    assert count(f"SELECT count(*) AS n FROM reports_of({a})") == 3            # her three leads
    assert count(f"SELECT count(*) AS n FROM reports_of({a}, false)") == 21    # all of Engineering below her
    assert count(f"SELECT count(*) AS n FROM reports_of({ceo}, false)") == 79
    assert "reports_of(" in agent.system_prompt(leave.manager_info(k))


def test_conversation_memory_follow_up(client, ids, monkeypatch):
    k = ids["Karthik Reddy"]
    turn1 = ScriptedLLM([tool_call("get_leave_request", employee_name="Rahul"),
                         say("Rahul asked for 6 days of CL; it breaks the 3-day rule.")])
    monkeypatch.setattr(agent, "OllamaChat", lambda: turn1)
    first = client.post("/api/chat", json={"question": "What did Rahul ask for?", "manager_id": k}).json()
    conv = first["conversation_id"]
    assert conv and first["answer"].startswith("Rahul")

    def propose_from_memory(messages):
        system = messages[0]["content"]
        assert "Rahul Sharma" in system and "failed checks: balance, max_consecutive_days" in system
        rid = int(system.split("Request #")[1].split(":")[0])     # the id remembered from turn 1
        return tool_call("propose_leave_decision", decision="reject", request_id=rid, note="Max 3 days of CL")
    turn2 = ScriptedLLM([propose_from_memory, say("Ready to reject; click Confirm.")])
    monkeypatch.setattr(agent, "OllamaChat", lambda: turn2)
    second = client.post("/api/chat", json={"question": "Reject his leave", "manager_id": k,
                                            "conversation_id": conv}).json()
    assert second["conversation_id"] == conv and second["actions"][0]["request"]["employee"] == "Rahul Sharma"
    roles = [m["role"] for m in turn2.calls[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]                 # turn 1 is in the history

    # Reopening the conversation shows both turns, with the action's *current* state.
    action_id = second["actions"][0]["action_id"]
    client.post(f"/api/actions/{action_id}/dismiss", json={"manager_id": k})
    full = client.get(f"/api/conversations/{conv}", params={"manager_id": k}).json()
    assert [m["role"] for m in full["messages"]] == ["user", "assistant", "user", "assistant"]
    assert full["messages"][3]["payload"]["actions"][0]["status"] == "dismissed"
    assert full["messages"][1]["payload"]["steps"][0]["name"] == "get_leave_request"
    listed = client.get("/api/conversations", params={"manager_id": k}).json()
    assert listed[0]["id"] == conv and listed[0]["messages"] == 4 and listed[0]["title"] == "What did Rahul ask for?"

    # Other managers can't see or continue it.
    other = ids["Sneha Kulkarni"]
    assert client.get(f"/api/conversations/{conv}", params={"manager_id": other}).status_code == 404
    out = client.post("/api/chat", json={"question": "hi", "manager_id": other, "conversation_id": conv}).json()
    assert out["error"] == "Conversation not found."
    assert client.get("/api/conversations/not-a-uuid", params={"manager_id": k}).status_code == 404
    assert client.delete(f"/api/conversations/{conv}", params={"manager_id": k}).json()["deleted"]


def _notify(channel, payload):
    with psycopg.connect(settings.database_url, autocommit=True) as c:
        c.execute("SELECT pg_notify(%s, %s)", (channel, payload))


def test_live_events_are_filtered_per_manager(client, ids):
    k = ids["Karthik Reddy"]

    def fire():
        time.sleep(0.5)
        _notify("hr_events", '{"event": "attendance", "count": 3}')                         # dropped
        _notify("hr_events", '{"event": "leave_request_created", "id": 1, "approver_id": -5}')  # not Karthik's
        _notify("hr_events", '{"event": "leave_request_created", "id": 2, "approver_id": %d}' % k)
        _notify("doc_events", '{"id": 9, "status": "ready"}')
    threading.Thread(target=fire, daemon=True).start()
    with client.stream("GET", "/api/events", params={"manager_id": k, "limit": 2}) as r:
        lines = [line for line in r.iter_lines() if line.startswith(("event:", "data:"))]
    assert lines[0] == "event: hr_events" and '"id": 2' in lines[1]
    assert lines[2] == "event: doc_events" and '"status": "ready"' in lines[3]


def test_errors_are_clean_json(ids, monkeypatch):
    with TestClient(main.app, raise_server_exceptions=False) as c:
        monkeypatch.setattr(leave, "list_managers", lambda: 1 / 0)
        r = c.get("/api/managers")
        assert r.status_code == 500 and r.json()["request_id"] == r.headers["x-request-id"]

        def db_down():
            raise psycopg.OperationalError("connection refused")
        monkeypatch.setattr(leave, "list_managers", db_down)
        r = c.get("/api/managers")
        assert r.status_code == 503 and "database" in r.json()["detail"].lower()

        assert c.get("/api/approvals", params={"manager_id": 99999}).status_code == 404
        assert c.post("/api/chat", json={"question": "", "manager_id": 1}).status_code == 422
        r = c.post("/api/approvals/1/decision", json={"manager_id": 1, "decision": "maybe"})
        assert r.status_code == 422


def test_stream_survives_unexpected_failure(client, ids, monkeypatch):
    from app import chat

    def boom(*a, **k):
        raise RuntimeError("kaboom")
        yield
    monkeypatch.setattr(chat, "run_agent", boom)
    with client.stream("POST", "/api/chat/stream", json={"question": "x", "manager_id": ids["Karthik Reddy"]}) as r:
        text = "".join(r.iter_text())
    assert "event: error" in text and "kaboom" not in text and text.rstrip().endswith("data: {}")
