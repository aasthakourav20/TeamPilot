"""FastAPI app: chat, conversations, approvals, documents, live events, health."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import psycopg
import psycopg_pool
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import chat, db, leave
from .config import settings
from .events import broadcaster, relevant
from .migrations import ensure_schema
from .rag import documents

log = logging.getLogger("teampilot.api")
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: open DB pools, apply migrations, start the live-event listener.
    Shutdown: the same in reverse.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    opened = db.open_pools()
    ensure_schema()
    broadcaster.start()
    yield
    await broadcaster.stop()
    if opened:
        db.close_pools()


app = FastAPI(title="TeamPilot API", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_methods=["*"], allow_headers=["*"])


class RequestLog:
    """Pure-ASGI middleware: X-Request-ID header + one log line per request."""

    def __init__(self, app):
        """Wrap the next ASGI app in the chain."""
        self.app = app

    async def __call__(self, scope, receive, send):
        """Give the request an id, return it as X-Request-ID, and log method, path,
        status and duration when the request ends.
        """
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid, start, status = uuid.uuid4().hex[:12], time.perf_counter(), {}
        scope.setdefault("state", {})["request_id"] = rid

        async def send_wrapper(msg):
            """Note the status code and add the X-Request-ID header as the response starts."""
            if msg["type"] == "http.response.start":
                status["code"] = msg["status"]
                msg["headers"] = [*msg.get("headers", []), (b"x-request-id", rid.encode())]
            await send(msg)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if scope["path"] != "/api/health":
                log.info("%s %s -> %s in %.0f ms [%s]", scope["method"], scope["path"],
                         status.get("code"), (time.perf_counter() - start) * 1000, rid)


app.add_middleware(RequestLog)


# --------------------------------------------------------------------------
# Errors: domain errors map to clean status codes; anything else is a 500 with an id
# --------------------------------------------------------------------------
def _rid(request: Request) -> str:
    """This request's id (set by RequestLog), for error responses and logs."""
    return request.scope.get("state", {}).get("request_id", "")


@app.exception_handler(leave.LeaveError)
async def _leave_error(request: Request, e: leave.LeaveError):
    """LeaveError -> HTTP 409 Conflict with its message."""
    return JSONResponse({"detail": str(e)}, status_code=409)


@app.exception_handler(documents.DocumentError)
async def _doc_error(request: Request, e: documents.DocumentError):
    """DocumentError -> its own status code (400, 404, 409, 413 or 415)."""
    return JSONResponse({"detail": str(e)}, status_code=e.status_code)


@app.exception_handler(chat.ConversationError)
async def _conv_error(request: Request, e: chat.ConversationError):
    """ConversationError -> HTTP 404."""
    return JSONResponse({"detail": str(e)}, status_code=404)


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(psycopg_pool.PoolTimeout)
async def _db_down(request: Request, e: Exception):
    """Database unreachable or pool exhausted -> HTTP 503, so the UI can say "try again"."""
    log.error("database unavailable: %s [%s]", e, _rid(request))
    return JSONResponse({"detail": "The database is unavailable. Try again in a moment.",
                         "request_id": _rid(request)}, status_code=503)


@app.exception_handler(Exception)
async def _unhandled(request: Request, e: Exception):
    # Runs outside RequestLog (Starlette's outermost middleware), so set the header here too.
    """Anything else -> HTTP 500 with the request id; details go to the log only."""
    log.exception("unhandled error [%s]", _rid(request))
    return JSONResponse({"detail": "Something went wrong on the server.", "request_id": _rid(request)},
                        status_code=500, headers={"X-Request-ID": _rid(request)})


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class HistoryItem(BaseModel):
    """One earlier chat message, for clients that send their own history."""
    role: str
    content: str


class ChatRequest(BaseModel):
    """Body of POST /api/chat and /api/chat/stream."""
    question: str = Field(min_length=1, max_length=2000)
    manager_id: int
    conversation_id: str | None = None
    history: list[HistoryItem] = []   # only used without conversation_id (stateless clients)


class DecisionRequest(BaseModel):
    """Body of an approve/reject from the Pending approvals panel."""
    manager_id: int
    decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = Field(default=None, max_length=500)


class ManagerOnly(BaseModel):
    """Body naming the manager who confirms or dismisses an action."""
    manager_id: int


def _require_manager(manager_id: int) -> dict:
    """Manager info, or HTTP 404 if the id is unknown."""
    info = leave.manager_info(manager_id)
    if not info:
        raise HTTPException(404, "Manager not found")
    return info


# --------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------
_health_cache: dict = {"at": 0.0, "value": None}


@app.get("/api/health")
def health():
    """Database, model provider + models, Kafka. Cached for 5 s (the UI polls it)."""
    if _health_cache["value"] and time.monotonic() - _health_cache["at"] < 5:
        return _health_cache["value"]
    out = {"database": False, "llm": False, "llm_provider": settings.llm_provider, "models": {},
           "kafka": False}
    try:
        with db.rw().connection() as conn:
            conn.execute("SELECT 1")
        out["database"] = True
    except Exception as e:
        out["database_error"] = str(e)
    if settings.llm_provider != "ollama":
        # shortcut: only checks that a key is set (a live call per poll would spend the
        # free-tier rate limit); a wrong key shows up as a clear chat error instead.
        out["llm"] = bool(settings.llm_api_key)
        out["models"] = {m: out["llm"] for m in (settings.chat_model, settings.embed_model)}
        if not out["llm"]:
            out["llm_error"] = "LLM_API_KEY is not set"
    else:
        try:
            tags = httpx.get(f"{settings.ollama_url}/api/tags", timeout=3).json()
            names = {m["name"] for m in tags.get("models", [])}
            out["llm"] = True
            for m in (settings.chat_model, settings.embed_model):
                out["models"][m] = any(n == m or n.startswith(m + ":") for n in names)
        except Exception as e:
            out["llm_error"] = str(e)
    try:
        from confluent_kafka.admin import AdminClient
        AdminClient({"bootstrap.servers": settings.kafka_bootstrap}).list_topics(timeout=2)
        out["kafka"] = True
    except Exception as e:
        out["kafka_error"] = str(e)
    out["ok"] = out["database"] and out["llm"] and all(out["models"].values()) and out["kafka"]
    _health_cache.update(at=time.monotonic(), value=out)
    return out


# --------------------------------------------------------------------------
# Managers and chat
# --------------------------------------------------------------------------
@app.get("/api/managers")
def managers():
    """Managers to choose from (everyone with active direct reports)."""
    return leave.list_managers()


@app.get("/api/managers/{manager_id}")
def manager(manager_id: int):
    """One manager with their team."""
    return _require_manager(manager_id)


@app.post("/api/chat")
def chat_json(req: ChatRequest):
    """Whole answer at once: conversation_id, answer, citations, steps, charts, actions, error."""
    return chat.chat_collect(req.question, req.manager_id, req.conversation_id,
                             [h.model_dump() for h in req.history])


@app.post("/api/chat/stream")
def chat_stream(req: ChatRequest):
    """Server-sent events: conversation, step, tool_call, tool_result, chart, action, answer, error, done."""
    def events():
        """Each agent event as one SSE message; a crash becomes an error event."""
        try:
            for ev in chat.chat_turn(req.question, req.manager_id, req.conversation_id,
                                     [h.model_dump() for h in req.history]):
                yield f"event: {ev['type']}\ndata: {json.dumps(db.jsonable(ev), ensure_ascii=False)}\n\n"
        except Exception:
            log.exception("chat stream failed")
            err = {"type": "error", "message": "Something went wrong while answering. Please try again."}
            yield f"event: error\ndata: {json.dumps(err)}\n\n"
        yield "event: done\ndata: {}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/api/conversations")
def conversations(manager_id: int):
    """The manager's recent conversations."""
    return chat.list_conversations(manager_id)


@app.get("/api/conversations/{conversation_id}")
def conversation(conversation_id: str, manager_id: int):
    """One conversation with its messages."""
    return chat.get_conversation(conversation_id, manager_id)


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, manager_id: int):
    """Delete one of the manager's conversations."""
    return chat.delete_conversation(conversation_id, manager_id)


# --------------------------------------------------------------------------
# Approvals
# --------------------------------------------------------------------------
@app.get("/api/approvals")
def approvals(manager_id: int):
    """Pending requests for the manager, with balance/policy checks and team overlap."""
    _require_manager(manager_id)
    return leave.pending_for_manager(manager_id)


@app.post("/api/approvals/{request_id}/decision")
def decide(request_id: int, body: DecisionRequest):
    """Approve or reject a request directly (no agent involved)."""
    return leave.decide_directly(request_id, body.manager_id, body.decision, body.note)


@app.post("/api/actions/{action_id}/confirm")
def confirm_action(action_id: str, body: ManagerOnly):
    """Apply an action the agent proposed (the Confirm button)."""
    return leave.resolve_action(action_id, body.manager_id, True)


@app.post("/api/actions/{action_id}/dismiss")
def dismiss_action(action_id: str, body: ManagerOnly):
    """Drop an action the agent proposed (the Dismiss button)."""
    return leave.resolve_action(action_id, body.manager_id, False)


# --------------------------------------------------------------------------
# Live events
# --------------------------------------------------------------------------
@app.get("/api/events")
async def events(request: Request, manager_id: int | None = None, limit: int | None = None):
    """SSE: leave-request events for this manager and all document status changes.

    `limit` closes the stream after that many events (handy for scripts and tests).
    """
    q = broadcaster.subscribe()

    async def gen():
        """Forward matching events to this client.

        After 15 s of quiet, send a ping comment so proxies keep the connection open,
        and stop once the client has gone.
        """
        sent = 0
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": ping\n\n"
                    continue
                if not relevant(ev, manager_id):
                    continue
                yield f"event: {ev['channel']}\ndata: {json.dumps(ev, default=str)}\n\n"
                sent += 1
                if limit and sent >= limit:
                    break
        finally:
            broadcaster.unsubscribe(q)
    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------
@app.post("/api/documents", status_code=202)
async def upload_document(file: UploadFile = File(...)):
    """Save the file, queue it on Kafka and return at once with status 'uploaded'.

    Returns {document, duplicate, queued}. duplicate=true: the same content was already
    uploaded (the existing document is returned). queued=false: Kafka didn't confirm; the
    worker's sweeper will still pick the document up.
    """
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB.")
    return await run_in_threadpool(documents.register_upload, file.filename or "", data)


@app.get("/api/documents")
def list_documents():
    """All documents, newest first, with their processing status."""
    return documents.list_documents()


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int):
    """One document's details."""
    return documents.get_document(doc_id)


@app.get("/api/documents/{doc_id}/chunks")
def get_document_chunks(doc_id: int, limit: int = 50):
    """The text chunks stored for a document (at most 500), for inspection."""
    return documents.document_chunks(doc_id, min(limit, 500))


@app.get("/api/documents/{doc_id}/file")
def get_document_file(doc_id: int):
    """The original file. PDFs open inline, so a citation can link to #page=N."""
    doc = documents.get_document(doc_id, True)
    return FileResponse(doc["storage_path"], media_type=doc["mime_type"] or "application/octet-stream",
                        filename=doc["filename"], content_disposition_type="inline")


@app.post("/api/documents/{doc_id}/reprocess", status_code=202)
def reprocess_document(doc_id: int):
    """Index a ready or failed document again (e.g. after changing EMBED_MODEL)."""
    return documents.reprocess_document(doc_id)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    """Delete a document, its chunks and its file."""
    return documents.delete_document(doc_id)
