"""Process one document: parse → chunk → embed → store. Used by the Kafka worker.

Status flow: uploaded → processing → ready | failed.
Claiming is a single UPDATE ... WHERE status = 'uploaded', so a document is processed
once even if Kafka delivers the event twice or the sweeper finds it at the same time.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .chunking import chunk_document
from ..config import settings
from ..db import rw
from .documents import notify
from .parsing import ParseError, parse_file
from . import retrieval
from .retrieval import EMBED_DIM, EmbeddingError, to_vector_literal

log = logging.getLogger("teampilot.ingest")

Embedder = Callable[[list[str]], list[list[float]]]


def claim(doc_id: int) -> dict | None:
    """Move a document to 'processing' if nobody else is working on it."""
    with rw().connection() as conn:
        return conn.execute(
            """UPDATE documents
               SET status = 'processing', status_changed_at = now(), attempts = attempts + 1,
                   error = NULL, chunks_embedded = 0
               WHERE id = %s AND (
                     status = 'uploaded'
                  OR (status = 'processing' AND status_changed_at < now() - make_interval(secs => %s)))
               RETURNING id, filename, title, storage_path, attempts""",
            (doc_id, settings.stuck_after_s)).fetchone()


def stuck_documents() -> list[int]:
    """Documents whose Kafka event was lost, or whose worker died mid-way."""
    with rw().connection() as conn:
        rows = conn.execute(
            """SELECT id FROM documents
               WHERE status IN ('uploaded', 'processing')
                 AND status_changed_at < now() - make_interval(secs => %s)
               ORDER BY id""", (settings.stuck_after_s,)).fetchall()
    return [r["id"] for r in rows]


def _set_failed(doc_id: int, message: str) -> None:
    """Mark a document failed with a readable error, and tell the UI."""
    with rw().connection() as conn:
        conn.execute(
            """UPDATE documents SET status = 'failed', error = %s, status_changed_at = now()
               WHERE id = %s""", (message[:1000], doc_id))
    notify(doc_id, "failed", error=message[:300])


def _embed_with_retry(embed: Embedder, texts: list[str], tries: int = 3) -> list[list[float]]:
    """Embed a batch, trying up to `tries` times (waits of 2 s, then 8 s).

    Also checks every vector has EMBED_DIM numbers, so a wrong EMBED_MODEL
    fails with a clear message.
    """
    for attempt in range(1, tries + 1):
        try:
            vecs = embed(texts)
            if len(vecs) != len(texts) or any(len(v) != EMBED_DIM for v in vecs):
                raise EmbeddingError(f"expected {len(texts)} vectors of {EMBED_DIM} dimensions; "
                                     f"check EMBED_MODEL ({settings.embed_model})")
            return vecs
        except EmbeddingError:
            if attempt == tries:
                raise
            time.sleep(2 * attempt ** 2)
    raise AssertionError("unreachable")


def process_document(doc_id: int, embed: Embedder | None = None) -> str:
    """Returns 'ready', 'failed', 'skipped' (not claimable) or 'deleted'."""
    embed = embed or retrieval.embed_documents
    doc = claim(doc_id)
    if not doc:
        return "skipped"
    notify(doc_id, "processing")
    started = time.monotonic()
    try:
        parsed = parse_file(doc["storage_path"], doc["filename"])
        chunks = chunk_document(parsed)
        title = parsed.title or doc["title"]
        with rw().connection() as conn:
            conn.execute("UPDATE documents SET num_chunks = %s, pages = %s, title = %s WHERE id = %s",
                         (len(chunks), parsed.pages, title, doc_id))

        vectors: list[list[float]] = []
        for i in range(0, len(chunks), settings.embed_batch):
            batch = chunks[i:i + settings.embed_batch]
            vectors += _embed_with_retry(embed, [c.embedding_text(title) for c in batch])
            with rw().connection() as conn:  # progress + heartbeat for the sweeper
                conn.execute("UPDATE documents SET chunks_embedded = %s, status_changed_at = now() "
                             "WHERE id = %s", (len(vectors), doc_id))
            notify(doc_id, "processing", chunks_embedded=len(vectors), num_chunks=len(chunks))

        with rw().connection() as conn, conn.transaction():
            alive = conn.execute("SELECT 1 FROM documents WHERE id = %s FOR UPDATE", (doc_id,)).fetchone()
            if not alive:
                log.info("document %s was deleted while processing", doc_id)
                return "deleted"
            conn.execute("DELETE FROM document_chunks WHERE document_id = %s", (doc_id,))
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO document_chunks (document_id, chunk_index, page, section, content, embedding)
                       VALUES (%s, %s, %s, %s, %s, %s::vector)""",
                    [(doc_id, c.index, c.page, c.section, c.content, to_vector_literal(v))
                     for c, v in zip(chunks, vectors)])
            conn.execute(
                """UPDATE documents SET status = 'ready', error = NULL, processed_at = now(),
                       status_changed_at = now(), num_chunks = %s, chunks_embedded = %s
                   WHERE id = %s""", (len(chunks), len(chunks), doc_id))
        notify(doc_id, "ready", num_chunks=len(chunks))
        log.info("document %s '%s': %d chunks in %.1fs", doc_id, title, len(chunks),
                 time.monotonic() - started)
        return "ready"
    except ParseError as e:
        _set_failed(doc_id, str(e))
    except EmbeddingError as e:
        _set_failed(doc_id, f"{e}. Check the embedding model ('{settings.embed_model}', provider "
                            f"'{settings.llm_provider}'), then reprocess.")
    except FileNotFoundError:
        _set_failed(doc_id, "The uploaded file is missing from storage. Upload it again.")
    except Exception as e:
        log.exception("document %s failed", doc_id)
        _set_failed(doc_id, f"{type(e).__name__}: {e}")
    return "failed"
