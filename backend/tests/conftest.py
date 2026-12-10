"""Test setup: a real Postgres (seeded by the generator) and a scripted LLM.

Run from backend/:
    DATABASE_URL=... READONLY_DATABASE_URL=... pytest -q
The database is re-seeded once per test session (destroys HR data in it).
"""

import hashlib
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://teampilot:teampilot@localhost:5432/teampilot")
os.environ.setdefault("READONLY_DATABASE_URL",
                      "postgresql://hr_readonly:readonly_pw@localhost:5432/teampilot")
os.environ.setdefault("SQL_TIMEOUT_MS", "1500")
os.environ.setdefault("UPLOAD_DIR", tempfile.mkdtemp(prefix="teampilot-uploads-"))
os.environ.setdefault("STUCK_AFTER_S", "300")
# Never call a real (billed) model API from tests, even if the shell exports a key.
os.environ["LLM_PROVIDER"] = "ollama"
os.environ["LLM_API_KEY"] = ""

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    subprocess.run([sys.executable, "main.py", "--reset", "--seed-only"], cwd=ROOT / "generator",
                   env={**os.environ}, check=True, capture_output=True)
    from app import db
    from app.migrations import ensure_schema
    db.open_pools()
    ensure_schema()
    with db.rw().connection() as conn:
        conn.execute("DELETE FROM documents")
    yield
    db.close_pools()


@pytest.fixture
def ids():
    from app import db
    with db.rw().connection() as conn:
        rows = conn.execute("SELECT id, full_name FROM employees").fetchall()
    return {r["full_name"]: r["id"] for r in rows}


class ScriptedLLM:
    """Plays back a list of assistant messages; records what it was sent."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, tools):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        if not self.script:
            return {"role": "assistant", "content": "(script exhausted)"}
        step = self.script.pop(0)
        return step(messages) if callable(step) else step


def tool_call(name, **args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def say(text):
    return {"role": "assistant", "content": text}


# --------------------------------------------------------------------------
# A deterministic stand-in for nomic-embed-text (Ollama isn't available in CI).
# Feature-hashed bag of words + bigrams: similar wording -> similar vectors.
# --------------------------------------------------------------------------
STOP = set("a an the of to in on for and or is are be by with at as it this that from per do does "
           "how many much what which who when can get my our your their there any".split())


def _stem(w):
    for suf in ("ies", "es", "s", "ing", "ed"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def hash_vec(text: str, dim: int = 768) -> list[float]:
    text = re.sub(r"^search_(query|document): ", "", text)
    words = [_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]
    feats = words + [f"{a}_{b}" for a, b in zip(words, words[1:])]
    v = [0.0] * dim
    for f in feats:
        h = int(hashlib.md5(f.encode()).hexdigest(), 16)
        v[h % dim] += 1.0 if (h >> 20) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


@pytest.fixture
def fake_embeddings(monkeypatch):
    """Route all embedding calls (indexing and search) to hash_vec."""
    from app.rag import retrieval as rag
    monkeypatch.setattr(rag, "embed_documents", lambda texts: [hash_vec(t) for t in texts])
    monkeypatch.setattr(rag, "embed_query", lambda text: hash_vec(text))
    monkeypatch.setattr(rag, "embedder_ready", lambda: True)


@pytest.fixture
def no_kafka(monkeypatch):
    """Record publishes instead of talking to a broker."""
    from app.rag import kafka_bus
    sent = []
    monkeypatch.setattr(kafka_bus, "publish_document", lambda doc, timeout=3: sent.append(doc["id"]) or True)
    return sent


@pytest.fixture
def clean_docs():
    from app import db
    with db.rw().connection() as conn:
        conn.execute("DELETE FROM documents")
    yield
