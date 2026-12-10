"""Document registry: store uploads, list/delete/reprocess, publish to Kafka.

The upload path does no parsing or embedding: it validates, saves the file, inserts
a row with status 'uploaded' and publishes an event. The worker does the rest.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path

from . import kafka_bus
from ..config import settings
from ..db import jsonable, rw
from .parsing import ALLOWED_EXTENSIONS

PUBLIC_COLUMNS = """id, title, filename, mime_type, status, error, num_chunks, chunks_embedded,
    pages, size_bytes, source, uploaded_at, processed_at, status_changed_at"""


class DocumentError(ValueError):
    """A user-facing document problem, carrying the HTTP status to return."""
    def __init__(self, message: str, status_code: int = 400):
        """message is shown to the user; status_code is the HTTP status (400 by default)."""
        super().__init__(message)
        self.status_code = status_code


def upload_dir() -> Path:
    """Folder for uploaded files (UPLOAD_DIR), created if missing.
    The API and the worker must see the same folder.
    """
    p = Path(settings.upload_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _title_from_filename(name: str) -> str:
    """'HR_Handbook.pdf' -> 'HR Handbook' (shown until the worker reads the real title)."""
    words = re.sub(r"[_\-]+", " ", Path(name).stem).split()
    return " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in words) or "Untitled"


def validate_upload(filename: str, data: bytes) -> str:
    """Check a file before saving it, and return a safe file name.

    Checks: allowed extension, not empty, under the size limit, and bytes that
    match the type (a real PDF header; no binary data in a text file). The name
    loses any folder part and is cut at 200 characters.
    """
    name = Path(filename or "").name.strip()
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentError(f"Unsupported file type '{ext or 'none'}'. Upload a PDF, TXT or MD file.", 415)
    if not data:
        raise DocumentError("The file is empty.")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise DocumentError(f"File is larger than {settings.max_upload_mb} MB.", 413)
    if ext == ".pdf" and not data[:1024].lstrip().startswith(b"%PDF-"):
        raise DocumentError("This doesn't look like a PDF file.", 415)
    if ext != ".pdf" and b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise DocumentError("This doesn't look like a text file.", 415)
    return name[:200]


def notify(doc_id: int, status: str, **extra) -> None:
    """Tell open UIs about a document status change (Postgres NOTIFY on doc_events;
    events.py forwards it over SSE).
    """
    with rw().connection() as conn:
        conn.execute("SELECT pg_notify('doc_events', %s)",
                     (json.dumps({"id": doc_id, "status": status, **extra}, default=str),))


def register_upload(filename: str, data: bytes, source: str = "upload") -> dict:
    """Save and queue a document. Returns {document, duplicate, queued}."""
    name = validate_upload(filename, data)
    digest = hashlib.sha256(data).hexdigest()
    with rw().connection() as conn:
        existing = conn.execute(f"SELECT {PUBLIC_COLUMNS} FROM documents WHERE sha256 = %s",
                                (digest,)).fetchone()
    if existing:
        return {"document": jsonable(existing), "duplicate": True, "queued": False}

    ext = Path(name).suffix.lower()
    path = upload_dir() / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(data)
    try:
        with rw().connection() as conn:
            doc = conn.execute(
                f"""INSERT INTO documents (filename, title, mime_type, storage_path, status, sha256,
                        size_bytes, source)
                    VALUES (%s, %s, %s, %s, 'uploaded', %s, %s, %s)
                    ON CONFLICT (sha256) DO NOTHING
                    RETURNING {PUBLIC_COLUMNS}, storage_path""",
                (name, _title_from_filename(name), ALLOWED_EXTENSIONS[ext], str(path), digest,
                 len(data), source)).fetchone()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if doc is None:  # same file uploaded concurrently
        path.unlink(missing_ok=True)
        with rw().connection() as conn:
            existing = conn.execute(f"SELECT {PUBLIC_COLUMNS} FROM documents WHERE sha256 = %s",
                                    (digest,)).fetchone()
        return {"document": jsonable(existing), "duplicate": True, "queued": False}
    notify(doc["id"], "uploaded")
    queued = kafka_bus.publish_document(doc)
    doc.pop("storage_path")
    return {"document": jsonable(doc), "duplicate": False, "queued": queued}


def list_documents() -> list[dict]:
    """All documents, newest first (public columns only, no file paths)."""
    with rw().connection() as conn:
        return jsonable(conn.execute(
            f"SELECT {PUBLIC_COLUMNS} FROM documents ORDER BY uploaded_at DESC, id DESC").fetchall())


def get_document(doc_id: int, with_path: bool = False) -> dict:
    """One document, or DocumentError 404. with_path adds storage_path (to serve the file)."""
    cols = PUBLIC_COLUMNS + (", storage_path" if with_path else "")
    with rw().connection() as conn:
        doc = conn.execute(f"SELECT {cols} FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not doc:
        raise DocumentError("Document not found.", 404)
    return doc if with_path else jsonable(doc)


def document_chunks(doc_id: int, limit: int = 50) -> list[dict]:
    """A document's stored chunks in order, for inspection."""
    get_document(doc_id)
    with rw().connection() as conn:
        return jsonable(conn.execute(
            """SELECT chunk_index, page, section, content FROM document_chunks
               WHERE document_id = %s ORDER BY chunk_index LIMIT %s""", (doc_id, limit)).fetchall())


def delete_document(doc_id: int) -> dict:
    """Delete the row (its chunks go by CASCADE), then the file, then tell the UI."""
    with rw().connection() as conn:
        row = conn.execute("DELETE FROM documents WHERE id = %s RETURNING storage_path",
                           (doc_id,)).fetchone()
    if not row:
        raise DocumentError("Document not found.", 404)
    Path(row["storage_path"]).unlink(missing_ok=True)
    notify(doc_id, "deleted")
    return {"id": doc_id, "deleted": True}


def reprocess_document(doc_id: int) -> dict:
    """Reset a ready or failed document to 'uploaded' and queue it again.

    Refused with 409 while the document is still being processed.
    """
    with rw().connection() as conn:
        doc = conn.execute(
            f"""UPDATE documents SET status = 'uploaded', error = NULL, attempts = 0,
                    chunks_embedded = 0, status_changed_at = now()
                WHERE id = %s AND status IN ('ready', 'failed')
                RETURNING {PUBLIC_COLUMNS}, storage_path""", (doc_id,)).fetchone()
    if not doc:
        get_document(doc_id)  # 404 if missing
        raise DocumentError("The document is still being processed.", 409)
    notify(doc_id, "uploaded")
    queued = kafka_bus.publish_document(doc)
    doc.pop("storage_path")
    return {"document": jsonable(doc), "queued": queued}
