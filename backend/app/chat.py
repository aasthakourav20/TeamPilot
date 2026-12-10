"""Conversation memory around the agent.

Each turn: load the last few messages and the tool facts of recent turns, run the
agent, then save the question, the answer, a compact "facts" string (so follow-ups like
"approve his leave" can resolve who "his" is) and the UI payload (steps, charts, actions,
citations) so a conversation can be reopened exactly as it was.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

from psycopg.types.json import Jsonb

from .agent import run_agent
from .db import jsonable, rw

HISTORY_MESSAGES = 6        # last 3 turns as chat messages
FACT_TURNS = 2              # tool facts from the last 2 answers go into the system prompt
MAX_FACTS_CHARS = 900
MAX_STORED_ROWS = 50


class ConversationError(ValueError):
    """Conversation missing or owned by another manager (the API returns HTTP 404)."""
    pass


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------
def _own(conn, conversation_id: str, manager_id: int) -> dict:
    """Return the conversation if it exists and belongs to this manager.

    The id is checked as a UUID first, so a malformed id is a clean "not found"
    instead of a database error.
    """
    try:
        uuid.UUID(str(conversation_id))
    except ValueError:
        raise ConversationError("Conversation not found.")
    conv = conn.execute("SELECT id, title FROM conversations WHERE id = %s AND manager_id = %s",
                        (conversation_id, manager_id)).fetchone()
    if not conv:
        raise ConversationError("Conversation not found.")
    return conv


def list_conversations(manager_id: int, limit: int = 30) -> list[dict]:
    """The manager's recent conversations, newest first, with message counts."""
    with rw().connection() as conn:
        return jsonable(conn.execute(
            """SELECT c.id, c.title, c.created_at, c.updated_at, count(m.id) AS messages
               FROM conversations c LEFT JOIN conversation_messages m ON m.conversation_id = c.id
               WHERE c.manager_id = %s GROUP BY c.id ORDER BY c.updated_at DESC LIMIT %s""",
            (manager_id, limit)).fetchall())


def get_conversation(conversation_id: str, manager_id: int) -> dict:
    """One conversation with all its messages, ready for the UI to redraw."""
    with rw().connection() as conn:
        conv = _own(conn, conversation_id, manager_id)
        msgs = conn.execute(
            """SELECT id, role, content, payload, created_at FROM conversation_messages
               WHERE conversation_id = %s ORDER BY id""", (conversation_id,)).fetchall()
        # Action cards: show their current state (confirmed/dismissed/expired), not the old one.
        ids = [a["action_id"] for m in msgs for a in (m["payload"] or {}).get("actions", [])]
        states = {}
        if ids:
            states = {str(r["id"]): r["status"] for r in conn.execute(
                "SELECT id, status FROM pending_actions WHERE id = ANY(%s::uuid[])", (ids,))}
        for m in msgs:
            for a in (m["payload"] or {}).get("actions", []):
                a["status"] = states.get(a["action_id"], a.get("status"))
    return jsonable({**conv, "messages": msgs})


def delete_conversation(conversation_id: str, manager_id: int) -> dict:
    """Delete a conversation the manager owns (its messages are deleted by CASCADE)."""
    with rw().connection() as conn:
        _own(conn, conversation_id, manager_id)
        conn.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))
    return {"id": conversation_id, "deleted": True}


def _create(conn, manager_id: int, question: str) -> dict:
    """Start a conversation titled after the question (cut near 60 characters, on a word)."""
    title = " ".join(question.split())
    title = title if len(title) <= 60 else title[:57].rsplit(" ", 1)[0] + "…"
    return conn.execute(
        "INSERT INTO conversations (id, manager_id, title) VALUES (%s, %s, %s) RETURNING id, title",
        (uuid.uuid4(), manager_id, title)).fetchone()


def _load_memory(conn, conversation_id) -> tuple[list[dict], str | None]:
    """The last HISTORY_MESSAGES messages, oldest first, and the facts of the last
    FACT_TURNS answers.
    """
    rows = conn.execute(
        """SELECT role, content, facts FROM conversation_messages WHERE conversation_id = %s
           ORDER BY id DESC LIMIT %s""", (conversation_id, HISTORY_MESSAGES)).fetchall()[::-1]
    history = [{"role": r["role"], "content": r["content"]} for r in rows]
    facts = [r["facts"] for r in rows if r["role"] == "assistant" and r["facts"]][-FACT_TURNS:]
    return history, ("\n".join(facts) or None)


# --------------------------------------------------------------------------
# Facts: a compact text version of what the tools returned
# --------------------------------------------------------------------------
def _fact(name: str, args: dict, data: dict) -> str | None:
    """One short line summarising a tool result, saved with the answer for follow-ups.

    Returns None for errors and repeated calls, which carry no new facts.
    """
    if not isinstance(data, dict) or data.get("error") or data.get("repeated"):
        return None
    if name == "run_sql":
        rows = data.get("rows") or []
        head = json.dumps(rows[:5], default=str, ensure_ascii=False)
        more = f" (+{len(rows) - 5} more)" if len(rows) > 5 else ""
        return f"- SQL found {len(rows)} row(s): {head}{more}"
    if name == "get_leave_request":
        out = []
        for r in data.get("requests", []):
            failed = [c["check"] for c in r.get("checks", []) if not c["ok"]]
            out.append(f"- Request #{r['id']}: {r['employee']} (employee id {r['employee_id']}), "
                       f"{r['leave_type_code']} {r['start_date']}..{r['end_date']}, {r['days']} days, "
                       f"{r['status']}; failed checks: {', '.join(failed) or 'none'}")
        return "\n".join(out)
    if name == "propose_leave_decision":
        r = data.get("request", {})
        return (f"- Proposed to {data.get('decision')} request #{r.get('id')} ({r.get('employee')}); "
                "waiting for the manager to click Confirm")
    if name == "search_documents":
        srcs = {f"{c['title']}" + (f" p.{c['page']}" if c.get("page") else "") for c in data.get("results", [])}
        return f"- Documents read: {', '.join(sorted(srcs))}" if srcs else None
    if name == "make_chart":
        return f"- Showed a {data.get('type')} chart '{data.get('title')}' with {len(data.get('data', []))} points"
    return None


def _trim_step(ev: dict) -> dict:
    """Cap the SQL rows saved with a step at MAX_STORED_ROWS, so stored chats stay small."""
    data = ev.get("data")
    if isinstance(data, dict) and isinstance(data.get("rows"), list) and len(data["rows"]) > MAX_STORED_ROWS:
        data = {**data, "rows": data["rows"][:MAX_STORED_ROWS], "truncated": True}
        return {**ev, "data": data}
    return ev


# --------------------------------------------------------------------------
# A turn
# --------------------------------------------------------------------------
def chat_turn(question: str, manager_id: int, conversation_id: str | None = None,
              history: list[dict] | None = None, llm=None) -> Iterator[dict]:
    """Yields a 'conversation' event first, then the agent's events."""
    with rw().connection() as conn:
        mgr_ok = conn.execute("SELECT 1 FROM employees WHERE id = %s", (manager_id,)).fetchone()
        if not mgr_ok:
            yield {"type": "error", "message": f"Unknown manager id {manager_id}."}
            return
        if conversation_id:
            try:
                conv = _own(conn, conversation_id, manager_id)
            except ConversationError as e:
                yield {"type": "error", "message": str(e)}
                return
            history, facts = _load_memory(conn, conversation_id)
        else:
            conv, facts = _create(conn, manager_id, question), None
        conn.execute("INSERT INTO conversation_messages (conversation_id, role, content) VALUES (%s, 'user', %s)",
                     (conv["id"], question))
    yield {"type": "conversation", "id": str(conv["id"]), "title": conv["title"]}

    payload = {"steps": [], "charts": [], "actions": [], "citations": []}
    fact_lines, last_call, answer = [], {}, None
    for ev in run_agent(question, manager_id, history, llm=llm, facts=facts):
        t = ev["type"]
        if t == "tool_call":
            last_call = ev
            payload["steps"].append(ev)
        elif t == "tool_result":
            payload["steps"].append(_trim_step(ev))
            f = _fact(ev["name"], last_call.get("args", {}), ev.get("data"))
            if f:
                fact_lines.append(f)
        elif t == "chart":
            payload["charts"].append(ev["chart"])
        elif t == "action":
            payload["actions"].append(ev["action"])
        elif t == "answer":
            answer = ev["content"]
            payload["citations"] = ev["citations"]
        elif t == "error":
            answer = None
            payload["error"] = ev["message"]
        yield ev

    content = answer or payload.get("error") or "No answer."
    facts_text = "\n".join(fact_lines)[:MAX_FACTS_CHARS] or None
    with rw().connection() as conn:
        conn.execute(
            """INSERT INTO conversation_messages (conversation_id, role, content, facts, payload)
               VALUES (%s, 'assistant', %s, %s, %s)""",
            (conv["id"], content, facts_text, Jsonb(jsonable(payload))))
        conn.execute("UPDATE conversations SET updated_at = now() WHERE id = %s", (conv["id"],))


def chat_collect(question: str, manager_id: int, conversation_id: str | None = None,
                 history: list[dict] | None = None, llm=None) -> dict:
    """Non-streaming chat_turn() for POST /api/chat: all events gathered into one dict."""
    out = {"conversation_id": None, "answer": None, "citations": [], "steps": [], "charts": [],
           "actions": [], "error": None}
    for ev in chat_turn(question, manager_id, conversation_id, history, llm):
        t = ev["type"]
        if t == "conversation":
            out["conversation_id"] = ev["id"]
        elif t in ("tool_call", "tool_result"):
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
