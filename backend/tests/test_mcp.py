"""Stage 5: the MCP server, in-process and over its real stdio and HTTP transports."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")
from mcp import Client, StdioServerParameters  # noqa: E402

import mcp_server  # noqa: E402
from app import leave  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def data(result):
    """One JSON object per tool, as text for the model and as structured content."""
    assert not result.is_error, result.content[0].text
    assert len(result.content) == 1
    parsed = json.loads(result.content[0].text)
    assert result.structured_content == parsed
    return parsed


def other_manager_with_pending(ids):
    """A manager other than Karthik with pending requests (the demo anchors stay untouched)."""
    ms = [m for m in leave.list_managers() if m["full_name"] != "Karthik Reddy" and m["pending"]]
    return max(ms, key=lambda m: m["pending"])


async def test_tools_and_safety_annotations(ids, monkeypatch):
    monkeypatch.setenv("MCP_MANAGER", "Karthik Reddy")
    async with Client(mcp_server.server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {"who_am_i", "run_sql", "search_documents", "make_chart", "list_pending_approvals",
                              "get_leave_request", "propose_leave_decision", "confirm_leave_decision",
                              "cancel_leave_decision", "list_documents"}
        assert tools["run_sql"].annotations.read_only_hint is True
        assert tools["confirm_leave_decision"].annotations.destructive_hint is True
        assert "reports_of" in (c.instructions or "")      # the schema travels with the server

        me = data(await c.call_tool("who_am_i", {}))
        assert me["full_name"] == "Karthik Reddy" and len(me["team"]) == 6 and me["today"]

        rows = data(await c.call_tool("run_sql", {"query": f"SELECT count(*) AS n FROM reports_of({me['id']})"}))
        assert rows["rows"] == [{"n": 6}]
        bad = await c.call_tool("run_sql", {"query": "DELETE FROM employees"})
        assert bad.is_error and "Only SELECT" in bad.content[0].text
        typo = await c.call_tool("run_sql", {"query": "SELECT name FROM employees"})
        assert typo.is_error and "full_name" in typo.content[0].text      # hint lets the model fix it

        chart = data(await c.call_tool("make_chart", {
            "query": "SELECT d.name AS department, count(*) AS people FROM employees e "
                     "JOIN departments d ON d.id = e.department_id GROUP BY 1",
            "chart_type": "bar", "x": "department", "y": "people", "title": "Headcount"}))
        assert len(chart["data"]) == 6

        schema = await c.read_resource("teampilot://schema")
        assert "leave_requests" in schema.contents[0].text
        prompt = await c.get_prompt("review_approvals", {})
        assert "list_pending_approvals" in prompt.messages[0].content.text


async def test_two_step_decision_is_scoped_to_the_manager(ids, monkeypatch):
    mgr = other_manager_with_pending(ids)
    monkeypatch.setenv("MCP_MANAGER", str(mgr["id"]))
    async with Client(mcp_server.server) as c:
        pending = data(await c.call_tool("list_pending_approvals", {}))["requests"]
        req = pending[0]
        assert {ch["check"] for ch in req["checks"]} >= {"balance"}

        prop = data(await c.call_tool("propose_leave_decision", {"decision": "approve", "request_id": req["id"]}))
        assert prop["request"]["status"] == "pending" and prop["action_id"]
        still = data(await c.call_tool("get_leave_request", {"request_id": req["id"]}))
        assert still["requests"][0]["status"] == "pending"            # nothing applied yet

        done = data(await c.call_tool("confirm_leave_decision", {"action_id": prop["action_id"]}))
        assert done["new_status"] == "approved"
        again = await c.call_tool("confirm_leave_decision", {"action_id": prop["action_id"]})
        assert again.is_error and "already confirmed" in again.content[0].text

        # Requests of other managers' teams are out of reach.
        other = await c.call_tool("propose_leave_decision", {"decision": "approve", "employee_name": "Rahul Sharma"})
        assert other.is_error and "No pending" in other.content[0].text


def test_manager_must_be_configured(ids):
    with pytest.raises(SystemExit, match="Set MCP_MANAGER"):
        mcp_server.resolve_manager(None)
    with pytest.raises(SystemExit, match="matches 0 managers"):
        mcp_server.resolve_manager("Nobody Here")
    assert mcp_server.resolve_manager(str(ids["Karthik Reddy"]))["full_name"] == "Karthik Reddy"
    assert mcp_server.resolve_manager("karthik")["full_name"] == "Karthik Reddy"


def _env(**extra):
    return {**os.environ, "MCP_MANAGER": "Karthik Reddy", "PYTHONPATH": str(BACKEND), **extra}


async def test_stdio_transport(ids):
    params = StdioServerParameters(command=sys.executable, args=[str(BACKEND / "mcp_server.py")],
                                   env=_env(), cwd=str(BACKEND))
    async with Client(params) as c:
        me = data(await c.call_tool("who_am_i", {}))
        assert me["full_name"] == "Karthik Reddy"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_http_transport(ids):
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "mcp_server.py", "--http", "--port", str(port)], cwd=BACKEND,
                            env=_env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(50):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.2)
        async with Client(f"http://127.0.0.1:{port}/mcp") as c:
            assert data(await c.call_tool("who_am_i", {}))["full_name"] == "Karthik Reddy"
            docs = data(await c.call_tool("list_documents", {}))
            assert isinstance(docs["documents"], list)
    finally:
        proc.terminate()
        proc.wait(10)
