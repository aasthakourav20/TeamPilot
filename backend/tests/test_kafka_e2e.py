"""End to end through Kafka: API upload -> topic -> worker loop -> pgvector.

Uses librdkafka's built-in mock cluster (a real Kafka-protocol broker inside this
process, listening on a local port), so no external broker is needed. Embeddings
are faked; everything else is the production code path.
"""

import dataclasses
import json
import logging
import re
import threading
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import db, main
from app.rag import documents, kafka_bus
from app.config import settings
from conftest import DOCS

worker = pytest.importorskip("worker")


@pytest.fixture
def mock_kafka(monkeypatch):
    from confluent_kafka import Producer

    found = {}

    class Grab(logging.Handler):
        def emit(self, rec):
            m = re.search(r"127\.0\.0\.1:\d+", rec.getMessage())
            if m and "addr" not in found:
                found["addr"] = m.group(0)

    lg = logging.getLogger("rdkafka-mock")
    lg.addHandler(Grab())
    lg.setLevel(logging.DEBUG)
    holder = Producer({"test.mock.num.brokers": 1, "debug": "mock", "logger": lg})
    holder.poll(0.5)
    assert "addr" in found, "could not start librdkafka mock cluster"
    test_settings = dataclasses.replace(settings, kafka_bootstrap=found["addr"], kafka_group="test-worker")
    monkeypatch.setattr(kafka_bus, "settings", test_settings)
    monkeypatch.setattr(kafka_bus, "_producer", None)
    monkeypatch.setattr(worker, "ensure_topic", lambda: None)   # mock broker auto-creates topics
    monkeypatch.setattr(worker, "embedder_ready", lambda: True)
    monkeypatch.setattr(worker, "SWEEP_EVERY_S", 3600)
    yield found["addr"]
    holder.flush(1)


def test_upload_flows_through_kafka_to_ready(mock_kafka, clean_docs, fake_embeddings):
    listener = psycopg.connect(settings.database_url, autocommit=True)
    listener.execute("LISTEN doc_events")

    worker.STOP.clear()
    t = threading.Thread(target=worker.run, daemon=True)
    t.start()
    try:
        with TestClient(main.app) as client:
            ids = []
            for name in ("Leave_Policy.pdf", "WFH_Policy.md"):
                r = client.post("/api/documents", files={"file": (name, (DOCS / name).read_bytes())})
                assert r.status_code == 202 and r.json()["queued"] is True, r.json()
                ids.append(r.json()["document"]["id"])

            deadline = time.time() + 60
            while time.time() < deadline and any(documents.get_document(i)["status"] != "ready" for i in ids):
                time.sleep(0.5)
            docs = [documents.get_document(i) for i in ids]
            assert [d["status"] for d in docs] == ["ready", "ready"], docs

            # The UI sees Uploaded -> Processing -> Ready for each document.
            seen = {}
            for n in listener.notifies(timeout=2):
                ev = json.loads(n.payload)
                if ev["id"] in ids and (not seen.get(ev["id"]) or seen[ev["id"]][-1] != ev["status"]):
                    seen.setdefault(ev["id"], []).append(ev["status"])
            for i in ids:
                assert seen[i] == ["uploaded", "processing", "ready"], seen

            # A duplicate event (Kafka is at-least-once) doesn't re-index anything.
            before = documents.get_document(ids[0])["processed_at"]
            assert kafka_bus.publish_document(documents.get_document(ids[0], with_path=True))
            time.sleep(4)
            assert documents.get_document(ids[0])["processed_at"] == before

            # The indexed documents are searchable right away.
            from app.rag import retrieval as rag
            hits = rag.search("How many days can I work from home each week?", k=3)
            assert any("2 days per week" in h["content"] for h in hits)
    finally:
        worker.STOP.set()
        t.join(20)
        listener.close()
    assert not t.is_alive(), "worker did not stop"


def test_kafka_down_upload_still_saved(clean_docs, monkeypatch):
    """With no broker, upload still succeeds (queued=false) and the sweeper takes over."""
    test_settings = dataclasses.replace(settings, kafka_bootstrap="127.0.0.1:1")
    monkeypatch.setattr(kafka_bus, "settings", test_settings)
    monkeypatch.setattr(kafka_bus, "_producer", None)
    with TestClient(main.app) as client:
        t0 = time.time()
        r = client.post("/api/documents", files={"file": ("WFH_Policy.md", (DOCS / "WFH_Policy.md").read_bytes())})
        assert r.status_code == 202 and r.json()["queued"] is False
        assert time.time() - t0 < 6
        assert r.json()["document"]["status"] == "uploaded"
    with db.rw().connection() as conn:
        conn.execute("UPDATE documents SET status_changed_at = now() - interval '1 hour'")
    from app.rag.ingest import stuck_documents
    assert stuck_documents() == [r.json()["document"]["id"]]
