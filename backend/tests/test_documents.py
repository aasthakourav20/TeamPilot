"""Upload API, worker processing, status flow and hybrid search (fake embeddings)."""

import datetime as dt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, main
from app.rag import documents, ingest
from app.rag import retrieval as rag
from app.agent import run_agent_collect
from conftest import DOCS, ScriptedLLM, say, tool_call

SAMPLES = ["Leave_Policy.pdf", "HR_Handbook.pdf", "FlowDesk_Product_Manual.pdf", "WFH_Policy.md",
           "Travel_and_Expense_Policy.txt"]


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def upload(client, name, data=None):
    data = data if data is not None else (DOCS / name).read_bytes()
    return client.post("/api/documents", files={"file": (name, data)})


def status(doc_id):
    return documents.get_document(doc_id)["status"]


def test_upload_returns_immediately_then_worker_indexes(client, clean_docs, no_kafka, fake_embeddings):
    r = upload(client, "Leave_Policy.pdf")
    assert r.status_code == 202
    body = r.json()
    doc = body["document"]
    assert doc["status"] == "uploaded" and body["queued"] and no_kafka == [doc["id"]]
    assert doc["title"] == "Leave Policy" and doc["size_bytes"] > 1000

    assert ingest.process_document(doc["id"]) == "ready"
    d = client.get(f"/api/documents/{doc['id']}").json()
    assert d["status"] == "ready" and d["pages"] == 4 and d["num_chunks"] == d["chunks_embedded"] > 5
    chunks = client.get(f"/api/documents/{doc['id']}/chunks").json()
    assert chunks[0]["page"] == 1 and any(c["section"] == "5. Casual Leave (CL)" for c in chunks)
    # A second delivery of the same event does nothing.
    assert ingest.process_document(doc["id"]) == "skipped"
    # Original file can be opened (citation links).
    f = client.get(f"/api/documents/{doc['id']}/file")
    assert f.status_code == 200 and f.content[:5] == b"%PDF-"


def test_duplicate_and_invalid_uploads(client, clean_docs, no_kafka):
    first = upload(client, "WFH_Policy.md").json()
    again = upload(client, "WFH copy.md", (DOCS / "WFH_Policy.md").read_bytes()).json()
    assert again["duplicate"] and again["document"]["id"] == first["document"]["id"]
    assert len(no_kafka) == 1
    assert upload(client, "notes.docx", b"PK\x03\x04").status_code == 415
    assert upload(client, "fake.pdf", b"hello, not a pdf").status_code == 415
    assert upload(client, "empty.txt", b"").status_code == 400
    assert upload(client, "bin.txt", b"\x00\x01\x02" * 100).status_code == 415


def test_parse_failure_then_reprocess(client, clean_docs, no_kafka, fake_embeddings):
    doc = upload(client, "blank.txt", b"\n\n   \n").json()["document"]
    assert ingest.process_document(doc["id"]) == "failed"
    d = documents.get_document(doc["id"])
    assert d["status"] == "failed" and "No extractable text" in d["error"]
    r = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert r.status_code == 202 and r.json()["document"]["status"] == "uploaded"
    assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 409   # not finished yet


def test_embedding_outage_marks_failed_with_hint(client, clean_docs, no_kafka, monkeypatch):
    def down(texts):
        raise rag.EmbeddingError("Embedding failed: connection refused")
    monkeypatch.setattr(rag, "embed_documents", down)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    doc = upload(client, "WFH_Policy.md").json()["document"]
    assert ingest.process_document(doc["id"]) == "failed"
    err = documents.get_document(doc["id"])["error"]
    assert "nomic-embed-text" in err and "reprocess" in err


def test_wrong_embedding_size_is_caught(client, clean_docs, no_kafka, monkeypatch):
    monkeypatch.setattr(rag, "embed_documents", lambda texts: [[0.1] * 384 for _ in texts])
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    doc = upload(client, "WFH_Policy.md").json()["document"]
    assert ingest.process_document(doc["id"]) == "failed"
    assert "768" in documents.get_document(doc["id"])["error"]


def test_delete_removes_file_and_chunks(client, clean_docs, no_kafka, fake_embeddings):
    doc = upload(client, "WFH_Policy.md").json()["document"]
    ingest.process_document(doc["id"])
    path = Path(documents.get_document(doc["id"], with_path=True)["storage_path"])
    assert path.exists()
    assert client.delete(f"/api/documents/{doc['id']}").json()["deleted"]
    assert not path.exists() and client.get(f"/api/documents/{doc['id']}").status_code == 404
    with db.rw().connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM document_chunks WHERE document_id=%s",
                            (doc["id"],)).fetchone()["n"] == 0


def test_sweeper_finds_lost_and_abandoned_documents(client, clean_docs, no_kafka, fake_embeddings):
    lost = upload(client, "WFH_Policy.md").json()["document"]["id"]
    fresh = upload(client, "Travel_and_Expense_Policy.txt").json()["document"]["id"]
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    with db.rw().connection() as conn:
        conn.execute("UPDATE documents SET status_changed_at=%s WHERE id=%s", (old, lost))
    assert ingest.stuck_documents() == [lost]               # fresh one is left to Kafka
    # A worker that died mid-document: 'processing' for too long is claimable again.
    with db.rw().connection() as conn:
        conn.execute("UPDATE documents SET status='processing', status_changed_at=%s WHERE id=%s",
                     (old, lost))
    assert ingest.process_document(lost) == "ready"
    # ...but a document another worker is actively processing is not.
    with db.rw().connection() as conn:
        conn.execute("UPDATE documents SET status='processing', status_changed_at=now() WHERE id=%s",
                     (fresh,))
    assert ingest.process_document(fresh) == "skipped"


def test_seed_docs_is_idempotent(clean_docs, no_kafka):
    from app.rag.seed_docs import seed
    first = seed(DOCS)
    assert len(first) == 5 and not any(r["duplicate"] for r in first)
    assert all(r["document"]["source"] == "sample" for r in first)
    assert all(r["duplicate"] for r in seed(DOCS))


@pytest.fixture
def indexed_samples(clean_docs, no_kafka, fake_embeddings):
    from app.rag.seed_docs import seed
    for r in seed(DOCS):
        assert ingest.process_document(r["document"]["id"]) == "ready"


@pytest.mark.parametrize("question,title,must_contain", [
    ("How many sick leaves do employees get per year?", "Leave Policy", "Sick Leave"),
    ("What's the notice period for resignation?", "Employee Handbook", "notice period"),
    ("first response time for High priority tickets", "FlowDesk 4.2 User Manual", "First response: 4 hours"),
    ("hotel limit per night in Bengaluru for managers", "Travel and Expense Policy", "INR 10,000"),
    ("how many days a week can I work from home", "Work From Home Policy", "2 days per week"),
    ("Is Diwali a company holiday?", "Leave Policy", "Diwali"),
])
def test_hybrid_search_finds_the_right_passage(indexed_samples, question, title, must_contain):
    hits = rag.search(question, k=3)
    assert any(h["title"] == title and must_contain.lower() in h["content"].lower() for h in hits), \
        [(h["title"], h["section"], h["content"][:80]) for h in hits]


def test_keyword_side_handles_exact_terms(indexed_samples, monkeypatch):
    # Even with a useless query vector, exact terms like "SPF" are found by full-text search.
    monkeypatch.setattr(rag, "embed_query", lambda text: [0.0] * 767 + [1.0])
    hits = rag.search("SPF DKIM", k=3)
    assert hits[0]["title"] == "FlowDesk 4.2 User Manual" and "SPF" in hits[0]["content"]


def test_agent_answers_with_citations_from_real_index(indexed_samples, ids):
    llm = ScriptedLLM([tool_call("search_documents", query="sick leave days per year"),
                       say("Employees get 12 days of sick leave per year [1].")])
    out = run_agent_collect("How many sick leaves do employees get per year?", ids["Karthik Reddy"],
                            llm=llm)
    cite = out["citations"][0]
    assert cite["n"] == 1 and cite["title"] == "Leave Policy" and cite["page"] in (1, 2)
    tool_msg = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert '"ref": "[1]"' in tool_msg["content"] and "Leave Policy" in tool_msg["content"]
