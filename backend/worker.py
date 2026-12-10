"""RAG worker: consumes "document-uploaded" events and indexes the documents.

    python worker.py

Loop:
  1. Wait until the embedding model is usable (Ollama: pulled; hosted API: key set).
  2. Poll Kafka; for each event, process the document, then commit the offset.
  3. Every SWEEP_EVERY_S, process documents stuck in 'uploaded' or 'processing'
     (Kafka was down at upload time, or a worker died mid-document).
Stops cleanly on SIGTERM/SIGINT after finishing the current document.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time

from app import db
from app.config import settings
from app.rag.ingest import process_document, stuck_documents
from app.rag.kafka_bus import consumer, ensure_topic
from app.migrations import ensure_schema
from app.rag.retrieval import embedder_ready

log = logging.getLogger("teampilot.worker")
SWEEP_EVERY_S = 30
READY_TTL_S = 60          # re-check the embedder at most once a minute while it's healthy
STOP = threading.Event()
_ready_until = 0.0


def _handle_stop(signum, frame):
    """SIGTERM/SIGINT: ask the loop to stop after the current document."""
    log.info("stopping after the current document...")
    STOP.set()


def embedder_available() -> bool:
    """embedder_ready(), cached for READY_TTL_S so the poll loop doesn't hit the embedder every second."""
    global _ready_until
    if time.monotonic() < _ready_until:
        return True
    if embedder_ready():
        _ready_until = time.monotonic() + READY_TTL_S
        return True
    return False


def wait_for_embedder() -> None:
    """Block until the embedder is usable or a stop is requested; log every 30 s."""
    waited = 0
    while not STOP.is_set() and not embedder_available():
        if waited % 30 == 0:
            log.info("waiting for embedding model '%s' (provider %s) ...", settings.embed_model,
                     settings.llm_provider)
        STOP.wait(5)
        waited += 5


def connect_kafka():
    """Make sure the topic exists and return a consumer.

    Retries after 2 s, doubling up to 30 s. Returns None if stopped first.
    """
    delay = 2
    while not STOP.is_set():
        try:
            ensure_topic()
            return consumer()
        except Exception as e:
            log.warning("Kafka not ready (%s); retrying in %ss", e, delay)
            STOP.wait(delay)
            delay = min(delay * 2, 30)
    return None


def sweep() -> None:
    """Process documents stuck in 'uploaded' or 'processing' (lost event, crashed worker)."""
    for doc_id in stuck_documents():
        log.info("sweeper: picking up document %s", doc_id)
        process_document(doc_id)


def run() -> None:
    """The worker loop. Returns when STOP is set."""
    opened = db.open_pools()
    ensure_schema()
    c = connect_kafka()
    last_sweep = 0.0
    try:
        wait_for_embedder()   # don't take events until documents can actually be embedded
        while not STOP.is_set() and c is not None:
            if time.monotonic() - last_sweep > SWEEP_EVERY_S and embedder_available():
                sweep()
                last_sweep = time.monotonic()
            msg = c.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                log.warning("kafka error: %s", msg.error())
                continue
            try:
                event = json.loads(msg.value())
                doc_id = int(event["document_id"])
            except (ValueError, KeyError, TypeError):
                log.error("skipping malformed event at offset %s: %r", msg.offset(), msg.value()[:200])
                c.commit(message=msg, asynchronous=False)
                continue
            wait_for_embedder()   # the embedder went away mid-run: hold the event until it's back
            if STOP.is_set():
                break             # offset not committed: the event is redelivered next start
            outcome = process_document(doc_id)
            log.info("event offset %s: document %s -> %s", msg.offset(), doc_id, outcome)
            c.commit(message=msg, asynchronous=False)
    finally:
        if c is not None:
            c.close()
        if opened:
            db.close_pools()
        log.info("worker stopped")


def main() -> None:
    """Entry point: logging, signal handlers, then run()."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    run()


if __name__ == "__main__":
    main()
