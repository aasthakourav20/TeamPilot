"""Tools the agent can call. Each returns (result_for_model, ui_payload)."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import leave
from .config import settings
from .rag import retrieval
from .text_to_sql.sql_tool import run_readonly_sql

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "run_sql",
        "description": ("Run ONE read-only PostgreSQL SELECT over the HR tables (employees, departments, "
                        "leave_requests, leave_balance_summary, attendance, ...). Use it for any question "
                        "about people, leave, balances or attendance. If it returns an error, fix the "
                        "query and call it again."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "A single SELECT statement."},
        }, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "search_documents",
        "description": ("Search company documents (leave policy, HR handbook, WFH policy, travel & "
                        "expense policy, product manuals). Use it for any question about rules, policy "
                        "or how something works. Results are numbered [1], [2]... cite them."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for, in plain words."},
        }, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "make_chart",
        "description": ("Draw a chart for the user. Give a SELECT that returns one label column (x) and "
                        "one or more numeric columns (y). Use it when the user asks for a chart/graph/plot."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "SELECT returning the chart data."},
            "chart_type": {"type": "string", "enum": ["bar", "line", "pie"]},
            "x": {"type": "string", "description": "Column for labels / x axis."},
            "y": {"type": "string", "description": "Numeric column(s), comma-separated."},
            "title": {"type": "string"},
        }, "required": ["query", "chart_type", "x", "y", "title"]}}},
    {"type": "function", "function": {
        "name": "get_leave_request",
        "description": ("Look up a leave request you are the approver for, by employee name or request id. "
                        "Returns dates, days, balance check, max-consecutive-days check and teammates "
                        "off at the same time. Use it before judging or deciding a request."),
        "parameters": {"type": "object", "properties": {
            "employee_name": {"type": "string"},
            "request_id": {"type": "integer"},
        }}}},
    {"type": "function", "function": {
        "name": "propose_leave_decision",
        "description": ("Prepare approving or rejecting a pending leave request. This does NOT apply it: "
                        "the manager sees a card and clicks Confirm. Use it when the user asks to "
                        "approve or reject someone's leave."),
        "parameters": {"type": "object", "properties": {
            "decision": {"type": "string", "enum": ["approve", "reject"]},
            "employee_name": {"type": "string"},
            "request_id": {"type": "integer"},
            "note": {"type": "string", "description": "Optional note to the employee."},
        }, "required": ["decision"]}}},
]

TOOL_NAMES = {t["function"]["name"] for t in TOOL_SPECS}


@dataclass
class TurnContext:
    """Per-question state shared by tool calls: who is asking, what was found."""
    manager_id: int
    citations: list[dict] = field(default_factory=list)


def _int_or_none(v):
    """Models sometimes send ids as strings or ""; return an int or None."""
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def execute(name: str, args: dict, ctx: TurnContext) -> tuple[dict, dict]:
    """Run a tool. Returns (compact result for the model, payload for the UI)."""
    if name not in TOOL_NAMES:
        return ({"error": f"Unknown tool '{name}'. Available: {', '.join(sorted(TOOL_NAMES))}."},
                {"error": f"unknown tool {name}"})
    try:
        return _TOOLS[name](args or {}, ctx)
    except leave.LeaveError as e:
        return {"error": str(e)}, {"error": str(e)}
    except retrieval.EmbeddingError as e:
        return ({"error": str(e), "hint": "Document search is unavailable right now."},
                {"error": str(e)})
    except Exception as e:  # never let a tool crash the agent loop
        return {"error": f"{type(e).__name__}: {e}"}, {"error": str(e)}


def _run_sql(args, ctx):
    """Tool run_sql: run the model's SELECT through the safe SQL path."""
    res = run_readonly_sql(str(args.get("query") or args.get("sql") or ""))
    return res.for_llm(), res.for_ui()


def _search_documents(args, ctx):
    """Tool search_documents: hybrid search over the indexed documents.

    Hits are numbered [n] across the whole turn, so citations stay unique if
    the tool is called more than once.
    """
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query is required"}, {"error": "empty query"}
    hits = retrieval.search(query)
    if not hits:
        return ({"results": [], "note": "No indexed documents matched (none may be uploaded yet). "
                                         "Say you couldn't find it in the documents."},
                {"query": query, "results": []})
    results = []
    for h in hits:
        n = len(ctx.citations) + 1
        cite = {"n": n, "document_id": h["document_id"], "title": h["title"],
                "filename": h["filename"], "page": h["page"], "section": h["section"],
                "snippet": h["content"][:400], "score": float(h["score"])}
        ctx.citations.append(cite)
        loc = "".join(f", {x}" for x in (h["section"], f"p.{h['page']}" if h["page"] else None) if x)
        results.append({"ref": f"[{n}]", "source": f"{h['title']}{loc}", "text": h["content"]})
    return {"results": results}, {"query": query, "results": ctx.citations[-len(hits):]}


def _make_chart(args, ctx):
    """Tool make_chart: run the SELECT (100 rows max) and return chart data.

    Checks that the x/y columns exist and y is numeric. The model gets only a
    preview; the UI gets the full data.
    """
    chart_type = args.get("chart_type") or "bar"
    if chart_type not in ("bar", "line", "pie"):
        chart_type = "bar"
    res = run_readonly_sql(str(args.get("query") or ""), limit=100)
    if res.error:
        return res.for_llm(), res.for_ui()
    if not res.rows:
        return {"error": "The query returned no rows, so there is nothing to chart."}, res.for_ui()
    cols = res.columns
    x = args.get("x") or cols[0]
    ys = [c.strip() for c in str(args.get("y") or "").split(",") if c.strip()]
    if not ys:
        ys = [c for c in cols if c != x and isinstance(res.rows[0].get(c), (int, float))]
    missing = [c for c in [x, *ys] if c not in cols]
    if missing:
        return ({"error": f"Column(s) {missing} not in the result. Result columns: {cols}. "
                          "Call make_chart again with x and y set to those column names."},
                res.for_ui())
    data = []
    for r in res.rows:
        point = {x: r[x] if r[x] is not None else "(none)"}
        for y in ys:
            try:
                point[y] = float(r[y]) if r[y] is not None else 0
            except (TypeError, ValueError):
                return ({"error": f"Column '{y}' is not numeric. Use a COUNT/SUM column for y."},
                        res.for_ui())
        data.append(point)
    chart = {"type": chart_type, "title": args.get("title") or "", "x": x, "y": ys,
             "data": data, "sql": res.sql}
    preview = data[: min(len(data), settings.sql_rows_to_llm)]
    return ({"chart": "shown to the user", "points": len(data), "data": preview,
             "next": "Briefly describe what the chart shows."}, chart)


def _get_leave_request(args, ctx):
    """Tool get_leave_request: a request with its balance, rule and overlap checks."""
    out = leave.request_details(ctx.manager_id, _int_or_none(args.get("request_id")),
                                args.get("employee_name"))
    return out, out


def _propose(args, ctx):
    """Tool propose_leave_decision: prepare an action card. The model is told the
    manager still has to click Confirm.
    """
    card = leave.propose_decision(
        ctx.manager_id, str(args.get("decision") or ""), _int_or_none(args.get("request_id")),
        args.get("employee_name"), args.get("note"))
    req = card["request"]
    failed = [c["detail"] for c in req["checks"] if not c["ok"]]
    for_llm = {
        "status": "proposed, waiting for the manager to click Confirm",
        "decision": card["decision"],
        "request": f"#{req['id']} {req['employee']}: {req['leave_type']} {req['start_date']} to "
                   f"{req['end_date']} ({req['days']} days)",
        "warnings": failed,
        "next": "Tell the user to confirm with the button. Mention any warnings.",
    }
    return for_llm, card


_TOOLS = {
    "run_sql": _run_sql,
    "search_documents": _search_documents,
    "make_chart": _make_chart,
    "get_leave_request": _get_leave_request,
    "propose_leave_decision": _propose,
}
