"""TeamPilot MCP server: the assistant's tools for Claude Desktop, Cursor and other MCP clients.

    python mcp_server.py                         # stdio (Claude Desktop, Cursor command)
    python mcp_server.py --http --port 8001      # streamable HTTP at http://host:8001/mcp

The signed-in manager comes from MCP_MANAGER (a name like "Karthik Reddy" or an employee
id), set when the server starts. Tools never take a manager argument, so a model can't act
as someone else. Leave decisions are two-step: propose_leave_decision prepares one, and
nothing changes until confirm_leave_decision is called (MCP clients ask the person first,
because that tool is marked destructive).

Uses the same code as the web app (app/tools.py, app/leave.py, app/text_to_sql/, app/rag/ ...), so the
SQL guard, read-only role and approval checks are identical.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, Literal
from zoneinfo import ZoneInfo

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from app import db, leave
from app.config import settings
from app.db import jsonable
from app.migrations import ensure_schema
from app.rag import documents
from app.text_to_sql.schema import schema_text
from app.tools import TurnContext, execute

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
PREPARES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)

_manager: dict | None = None


def resolve_manager(value: str | None) -> dict[str, Any]:
    """MCP_MANAGER -> manager info. Accepts an employee id or a (partial) full name."""
    if not value:
        raise SystemExit("Set MCP_MANAGER to the signed-in manager's name or employee id, "
                         "for example MCP_MANAGER='Karthik Reddy'.")
    managers = leave.list_managers()
    if value.strip().isdigit():
        match = [m for m in managers if m["id"] == int(value)]
    else:
        match = [m for m in managers if value.strip().lower() in m["full_name"].lower()]
    if len(match) != 1:
        names = ", ".join(m["full_name"] for m in managers)
        raise SystemExit(f"MCP_MANAGER={value!r} matches {len(match)} managers. Managers: {names}")
    return leave.manager_info(match[0]["id"])


@asynccontextmanager
async def lifespan(server: MCPServer):
    """Startup: open DB pools, apply migrations and resolve MCP_MANAGER once.
    That manager is who every tool acts for.
    """
    global _manager
    opened = db.open_pools()
    await anyio.to_thread.run_sync(ensure_schema)
    _manager = await anyio.to_thread.run_sync(resolve_manager, os.getenv("MCP_MANAGER"))
    try:
        yield {}
    finally:
        if opened:
            db.close_pools()


INSTRUCTIONS = f"""TeamPilot answers HR questions for a people manager at an Indian company.
Use run_sql for people, leave, balances and attendance; search_documents for policy
(cite the source title and page); get_leave_request before judging a request.
To approve or reject leave: propose_leave_decision, show the person the summary and any
warnings, and only call confirm_leave_decision after they agree.
Call who_am_i first to learn the manager's id and team.

{schema_text()}"""

server = MCPServer("TeamPilot", title="TeamPilot HR assistant", instructions=INSTRUCTIONS,
                   version="1.0.0", lifespan=lifespan)


def _me() -> dict[str, Any]:
    """The signed-in manager; ToolError if startup hasn't finished."""
    if _manager is None:
        raise ToolError("Server is still starting.")
    return _manager


async def _tool(name: str, args: dict) -> dict[str, Any]:
    """Run one of the shared agent tools in a worker thread; errors become ToolError."""
    result, payload = await anyio.to_thread.run_sync(execute, name, args, TurnContext(manager_id=_me()["id"]))
    if "error" in result:
        hint = f" Hint: {result['hint']}" if result.get("hint") else ""
        raise ToolError(f"{result['error']}{hint}")
    return jsonable(payload)


async def _call(fn, *args):
    """Run a blocking app function in a worker thread; domain errors become ToolError."""
    try:
        return jsonable(await anyio.to_thread.run_sync(partial(fn, *args)))
    except (leave.LeaveError, documents.DocumentError) as e:
        raise ToolError(str(e)) from e


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
@server.tool(annotations=READ_ONLY)
async def who_am_i() -> dict[str, Any]:
    """The signed-in manager, their direct reports, and today's date. Call this first."""
    me = _me()
    return {**jsonable(me), "today": dt.datetime.now(ZoneInfo(settings.tz_name)).date().isoformat(),
            "notes": f"'My team' = reports_of({me['id']}); whole org below = reports_of({me['id']}, false)."}


@server.tool(annotations=READ_ONLY)
async def run_sql(query: str) -> dict[str, Any]:
    """Run ONE read-only PostgreSQL SELECT over the HR tables (schema in the server instructions).

    Runs as a read-only database role with a 5-second timeout and a 200-row limit.
    Returns {sql, columns, rows, truncated}. On an error, fix the query and call again.
    """
    return await _tool("run_sql", {"query": query})


@server.tool(annotations=READ_ONLY)
async def search_documents(query: str) -> dict[str, Any]:
    """Search company documents (leave policy, HR handbook, WFH, travel and expense, product manual).

    Returns passages with title, section and page. Cite them when you answer.
    """
    return await _tool("search_documents", {"query": query})


@server.tool(annotations=READ_ONLY)
async def make_chart(query: str, chart_type: Literal["bar", "line", "pie"], x: str, y: str, title: str) -> dict[str, Any]:
    """Run a SELECT and return chart-ready data: one label column (x) and numeric column(s) (y, comma-separated)."""
    return await _tool("make_chart", {"query": query, "chart_type": chart_type, "x": x, "y": y, "title": title})


@server.tool(annotations=READ_ONLY)
async def list_pending_approvals() -> dict[str, Any]:
    """Leave requests waiting for the signed-in manager, each with balance and policy checks and team overlap."""
    requests = await _call(leave.pending_for_manager, _me()["id"])
    return {"count": len(requests), "requests": requests}


@server.tool(annotations=READ_ONLY)
async def get_leave_request(employee_name: str | None = None, request_id: int | None = None) -> dict[str, Any]:
    """A leave request the signed-in manager approves, by employee name or request id, with its checks."""
    if not employee_name and not request_id:
        raise ToolError("Give employee_name or request_id.")
    return await _tool("get_leave_request", {"employee_name": employee_name, "request_id": request_id})


@server.tool(annotations=PREPARES)
async def propose_leave_decision(decision: Literal["approve", "reject"], employee_name: str | None = None,
                                 request_id: int | None = None, note: str | None = None) -> dict[str, Any]:
    """Prepare approving or rejecting a pending leave request. Changes nothing yet.

    Returns an action_id. Show the person the request and any failed checks, and call
    confirm_leave_decision with the action_id only after they agree. Proposals expire in 1 hour.
    """
    card = await _tool("propose_leave_decision", {"decision": decision, "employee_name": employee_name,
                                                  "request_id": request_id, "note": note})
    req = card["request"]
    return {"action_id": card["action_id"], "decision": decision, "request": req,
            "warnings": [c["detail"] for c in req["checks"] if not c["ok"]],
            "next": "Ask the person to confirm, then call confirm_leave_decision(action_id)."}


@server.tool(annotations=WRITES)
async def confirm_leave_decision(action_id: str) -> dict[str, Any]:
    """Apply a decision prepared by propose_leave_decision. Only call this after the person agrees."""
    return await _call(leave.resolve_action, action_id, _me()["id"], True)


@server.tool(annotations=PREPARES)
async def cancel_leave_decision(action_id: str) -> dict[str, Any]:
    """Drop a prepared decision without changing anything."""
    return await _call(leave.resolve_action, action_id, _me()["id"], False)


@server.tool(annotations=READ_ONLY)
async def list_documents() -> dict[str, Any]:
    """Company documents the assistant can search, with their processing status."""
    docs = await _call(documents.list_documents)
    keep = ("id", "title", "filename", "status", "pages", "num_chunks", "error")
    return {"documents": [{k: d[k] for k in keep} for d in docs]}


# --------------------------------------------------------------------------
# Resources and prompts
# --------------------------------------------------------------------------
@server.resource("teampilot://schema", name="HR database schema", mime_type="text/plain")
def schema_resource() -> str:
    """The HR database schema, as given to the model."""
    return schema_text()


@server.prompt(title="Review my pending approvals")
def review_approvals() -> str:
    """Go through every pending leave request, check it against policy and balance, and recommend."""
    return ("List my pending leave approvals with list_pending_approvals. For each request, check the "
            "relevant leave rules with search_documents and cite them. Recommend approve or reject with a "
            "one-line reason, flag any balance or consecutive-days problems and teammates away at the same "
            "time, and don't propose or confirm any decision until I say so.")


def main() -> None:
    """Command line: stdio by default; --http serves streamable HTTP with DNS-rebinding
    protection (only the allowed Host headers are accepted).
    """
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default=os.getenv("MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8001")))
    args = ap.parse_args()
    if not args.http:
        server.run("stdio")
        return
    # Inside Docker we bind 0.0.0.0 and are reached as localhost:<port> through the port mapping.
    allowed = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", f"localhost:{args.port},127.0.0.1:{args.port}").split(",")]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed,
                                         allowed_origins=[f"http://{h}" for h in allowed])
    server.run("streamable-http", host=args.host, port=args.port, transport_security=security)


if __name__ == "__main__":
    main()
