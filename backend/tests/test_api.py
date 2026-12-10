import json

import pytest
from fastapi.testclient import TestClient

from app import agent, main
from conftest import ScriptedLLM, say, tool_call


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def test_managers_and_team(client, ids):
    ms = client.get("/api/managers").json()
    assert len(ms) == 13
    karthik = next(m for m in ms if m["full_name"] == "Karthik Reddy")
    assert karthik["team_size"] == 6 and karthik["pending"] >= 2
    team = client.get(f"/api/managers/{karthik['id']}").json()["team"]
    assert "Rahul Sharma" in {p["full_name"] for p in team}


def test_approvals_panel_has_checks(client, ids):
    rows = client.get("/api/approvals", params={"manager_id": ids["Karthik Reddy"]}).json()
    rahul = next(r for r in rows if r["employee"] == "Rahul Sharma")
    assert {c["check"]: c["ok"] for c in rahul["checks"]}["max_consecutive_days"] is False


def busiest_other_manager(client, ids, skip=()):
    """A manager (not Karthik) with pending requests, so the demo anchors stay pending."""
    ms = [m for m in client.get("/api/managers").json()
          if m["full_name"] not in ("Karthik Reddy", *skip) and m["pending"] > 0]
    return max(ms, key=lambda m: m["pending"])["id"]


def test_direct_decision_and_conflict(client, ids):
    mgr = busiest_other_manager(client, ids)
    rows = client.get("/api/approvals", params={"manager_id": mgr}).json()
    if not rows:
        pytest.skip("no pending requests for this manager in this seed")
    rid = rows[0]["id"]
    r = client.post(f"/api/approvals/{rid}/decision", json={"manager_id": ids["Karthik Reddy"],
                                                            "decision": "approve"})
    assert r.status_code == 409                               # not the approver
    r = client.post(f"/api/approvals/{rid}/decision", json={"manager_id": mgr, "decision": "approve"})
    assert r.status_code == 200 and r.json()["new_status"] == "approved"
    r = client.post(f"/api/approvals/{rid}/decision", json={"manager_id": mgr, "decision": "approve"})
    assert r.status_code == 409


def test_chat_json_and_confirm(client, ids, monkeypatch):
    mgr = busiest_other_manager(client, ids)
    rows = client.get("/api/approvals", params={"manager_id": mgr}).json()
    if not rows:
        pytest.skip("no pending requests for this manager in this seed")
    name = rows[0]["employee"]
    llm = ScriptedLLM([tool_call("propose_leave_decision", decision="approve", request_id=rows[0]["id"]),
                       say(f"Click Confirm to approve {name}'s leave.")])
    monkeypatch.setattr(agent, "OllamaChat", lambda: llm)
    r = client.post("/api/chat", json={"question": f"Approve {name}'s leave", "manager_id": mgr})
    body = r.json()
    assert r.status_code == 200 and body["actions"]
    action_id = body["actions"][0]["action_id"]
    r = client.post(f"/api/actions/{action_id}/confirm", json={"manager_id": mgr})
    assert r.json()["new_status"] == "approved"


def test_chat_stream_sse(client, ids, monkeypatch):
    llm = ScriptedLLM([tool_call("run_sql", query="SELECT count(*) AS n FROM employees"), say("80 people.")])
    monkeypatch.setattr(agent, "OllamaChat", lambda: llm)
    with client.stream("POST", "/api/chat/stream",
                       json={"question": "How many employees?", "manager_id": ids["Karthik Reddy"]}) as r:
        text = "".join(r.iter_text())
    names = [line.split(": ", 1)[1] for line in text.splitlines() if line.startswith("event: ")]
    assert names == ["conversation", "step", "tool_call", "tool_result", "step", "answer", "done"]
    answer = [line for line in text.splitlines() if line.startswith("data: ") and "80 people" in line]
    assert json.loads(answer[0][6:])["content"] == "80 people."


def test_ollama_down_gives_clean_error(client, ids, monkeypatch):
    from app import llm as llm_mod
    monkeypatch.setattr(agent, "OllamaChat", lambda: llm_mod.OllamaChat(url="http://127.0.0.1:9"))
    body = client.post("/api/chat", json={"question": "hi", "manager_id": ids["Karthik Reddy"]}).json()
    assert body["error"] and "Could not reach Ollama" in body["error"]
    health = client.get("/api/health").json()
    assert health["database"] is True
