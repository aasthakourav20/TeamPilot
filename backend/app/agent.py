"""The agent loop: model ↔ tools until it answers, emitting events for the UI."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterator
from zoneinfo import ZoneInfo

from .config import settings
from .db import jsonable
from .leave import manager_info
from .llm import ChatModel, LLMError, OllamaChat, OpenAICompatChat, parse_tool_calls
from .text_to_sql.schema import schema_text
from .tools import TOOL_NAMES, TOOL_SPECS, TurnContext, execute

MAX_TOOL_RESULT_CHARS = 6000


def system_prompt(mgr: dict, facts: str | None = None) -> str:
    """Build the system prompt: date, the manager and their team, tool rules, HR schema.

    `facts` are compact tool results from earlier turns, so a follow-up such as
    "approve his leave" can work out who "his" is.
    """
    now = dt.datetime.now(ZoneInfo(settings.tz_name))
    today = now.date()
    week_start = today - dt.timedelta(days=today.weekday())
    team = "\n".join(f"  - {p['full_name']} (id {p['id']}, {p['job_title']})" for p in mgr["team"]) \
        or "  (no direct reports)"
    schema = schema_text().replace("<manager id>", str(mgr["id"]))
    return f"""You are TeamPilot, an HR assistant for managers at an Indian company.
Today is {today:%A} {today.isoformat()} (week started {week_start.isoformat()}), time {now:%H:%M} IST.
You are helping {mgr['full_name']} (employee id {mgr['id']}), {mgr['job_title']}, {mgr['department']}.
Their team (direct reports):
{team}

How to work:
- People, leave requests, balances, attendance -> run_sql.
- Rules, policy, entitlements, how-to -> search_documents. Cite facts from it as [1], [2].
- A question about a specific request (e.g. "does it follow policy?", "enough balance?") -> get_leave_request AND search_documents, then answer both parts.
- "Approve/reject <name>'s leave" -> propose_leave_decision. It only prepares the action; the manager must click Confirm. Never say it is approved/rejected yet.
- Chart/graph/plot requests -> make_chart.
- "my team" = the direct reports above: employee_id IN (SELECT reports_of({mgr['id']})).
  "my org", "my department", "everyone under me" = employee_id IN (SELECT reports_of({mgr['id']}, false)).
- "pending my approval" = leave_requests.approver_id = {mgr['id']} AND status = 'pending'.
- Follow-up questions ("his", "that request", "the same for last month") refer to the conversation so far.
- If a tool returns an error, fix your call and try again. Never invent numbers or names; use only tool results.
- Reply briefly in plain English, with names (not ids) and readable dates. Use a short list when there are several items.

{schema}{_facts_block(facts)}"""


def _facts_block(facts: str | None) -> str:
    """The optional "facts from earlier in this conversation" section of the prompt."""
    return f"\n\nFacts from earlier in this conversation (from tools):\n{facts}" if facts else ""


def _clip(obj) -> str:
    """A tool result as JSON, cut at MAX_TOOL_RESULT_CHARS so one big result can't
    fill the model's context window.
    """
    s = json.dumps(jsonable(obj), ensure_ascii=False)
    return s if len(s) <= MAX_TOOL_RESULT_CHARS else s[:MAX_TOOL_RESULT_CHARS] + '…"(truncated)"'


def _cited(answer: str, citations: list[dict]) -> list[dict]:
    """Keep only the citations the answer refers to ([1], [2] ...); if none, keep all."""
    nums = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
    used = [c for c in citations if c["n"] in nums]
    return used or citations  # model forgot to cite: still show what it read


def run_agent(question: str, manager_id: int, history: list[dict] | None = None,
              llm: ChatModel | None = None, facts: str | None = None) -> Iterator[dict]:
    """Yields events: step, tool_call, tool_result, chart, action, answer, error."""
    mgr = manager_info(manager_id)
    if not mgr:
        yield {"type": "error", "message": f"Unknown manager id {manager_id}."}
        return
    llm = llm or (OllamaChat() if settings.llm_provider == "ollama" else OpenAICompatChat())
    ctx = TurnContext(manager_id=manager_id)
    messages = [{"role": "system", "content": system_prompt(mgr, facts)}]
    for h in (history or [])[-8:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])[:2000]})
    messages.append({"role": "user", "content": question})

    seen: dict[str, str] = {}
    answer = None
    try:
        for step in range(settings.max_agent_steps):
            yield {"type": "step", "step": step + 1}
            msg = llm.chat(messages, TOOL_SPECS)
            calls = parse_tool_calls(msg, TOOL_NAMES)
            if not calls:
                answer = (msg.get("content") or "").strip()
                break
            messages.append({"role": "assistant", "content": msg.get("content") or "",
                             # Structured calls go back as received (ids, provider extras);
                             # calls the model wrote as text are rebuilt.
                             "tool_calls": msg.get("tool_calls") or
                             [{"function": {"name": n, "arguments": a}} for n, a in calls]})
            for name, args in calls:
                yield {"type": "tool_call", "name": name, "args": args}
                key = name + json.dumps(args, sort_keys=True)
                if key in seen:
                    result, payload = ({"note": "Same call as before; its result is above. "
                                                "Use it and answer."}, {"repeated": True})
                else:
                    result, payload = execute(name, args, ctx)
                    seen[key] = name
                ok = "error" not in result
                yield {"type": "tool_result", "name": name, "ok": ok, "data": payload}
                if ok and name == "make_chart":
                    yield {"type": "chart", "chart": payload}
                if ok and name == "propose_leave_decision":
                    yield {"type": "action", "action": payload}
                messages.append({"role": "tool", "tool_name": name, "content": _clip(result)})
        if not answer:
            messages.append({"role": "user", "content":
                             "Now answer my question using the tool results above. Do not call tools."})
            msg = llm.chat(messages, None)
            answer = (msg.get("content") or "").strip() or \
                "I couldn't work that out. Could you rephrase the question?"
    except LLMError as e:
        yield {"type": "error", "message": str(e)}
        return
    yield {"type": "answer", "content": answer, "citations": _cited(answer, ctx.citations)}


def run_agent_collect(question: str, manager_id: int, history=None, llm=None) -> dict:
    """Non-streaming wrapper: gathers events into one response."""
    out = {"answer": None, "citations": [], "steps": [], "charts": [], "actions": [], "error": None}
    for ev in run_agent(question, manager_id, history, llm):
        t = ev["type"]
        if t in ("tool_call", "tool_result"):
            out["steps"].append(ev)
        elif t == "chart":
            out["charts"].append(ev["chart"])
        elif t == "action":
            out["actions"].append(ev["action"])
        elif t == "answer":
            out["answer"], out["citations"] = ev["content"], ev["citations"]
        elif t == "error":
            out["error"] = ev["message"]
    return out
