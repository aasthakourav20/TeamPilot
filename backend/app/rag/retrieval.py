"""Embeddings (local Ollama, or a hosted OpenAI-compatible API) and hybrid search over document_chunks.

nomic-embed-text expects task prefixes: "search_query: " for questions and
"search_document: " for stored chunks. Hosted models get the plain text.

Search combines two rankings with reciprocal rank fusion (RRF):
- vector similarity (pgvector, cosine) for meaning ("time off when ill" ~ "sick leave")
- Postgres full-text (OR of the query's words) for exact terms ("SPF", "LOP", "HR-04")
"""

from __future__ import annotations

import math

import httpx

from ..config import settings
from ..db import rw
from ..llm import LLMError, api_post

RRF_K = 60
CANDIDATES = 20
EMBED_DIM = 768   # document_chunks.embedding is vector(768)


class EmbeddingError(RuntimeError):
    """Text couldn't be turned into vectors (model unreachable, missing or wrong size)."""
    pass


def fit_dim(v: list[float], dim: int = EMBED_DIM) -> list[float]:
    """Keep the first `dim` values and rescale to length 1. Valid for Matryoshka-trained
    models (OpenAI text-embedding-3, Gemini embeddings), whose leading values carry the meaning."""
    if len(v) < dim:
        raise EmbeddingError(f"EMBED_MODEL returns {len(v)} dimensions; at least {dim} are needed")
    v = v[:dim]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _embed(texts: list[str]) -> list[list[float]]:
    """Embed texts with the configured provider.

    Hosted API: POST /embeddings, each vector cut to EMBED_DIM by fit_dim().
    Ollama: POST /api/embed.
    """
    if settings.llm_provider != "ollama":
        try:
            data = api_post("embeddings", {"model": settings.embed_model, "input": texts})["data"]
            return [fit_dim(d["embedding"]) for d in sorted(data, key=lambda d: d.get("index", 0))]
        except LLMError as e:
            raise EmbeddingError(str(e)) from e
        except (KeyError, TypeError) as e:
            raise EmbeddingError(f"Unexpected embeddings response: {e}") from e
    try:
        r = httpx.post(f"{settings.ollama_url}/api/embed",
                       json={"model": settings.embed_model, "input": texts}, timeout=300)
        if r.status_code == 404:
            raise EmbeddingError(f"Embedding model '{settings.embed_model}' is not pulled in Ollama")
        r.raise_for_status()
        return r.json()["embeddings"]
    except (httpx.HTTPError, KeyError, ValueError) as e:
        raise EmbeddingError(f"Embedding failed: {e}") from e


def _prefix(task: str) -> str:
    """The task prefix nomic-embed-text was trained with; other models get none."""
    return f"search_{task}: " if settings.embed_model.startswith("nomic") else ""


def embed_query(text: str) -> list[float]:
    """Vector for a search question."""
    return _embed([_prefix("query") + text])[0]


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Vectors for document chunks, in the same order."""
    return _embed([_prefix("document") + t for t in texts])


def embedder_ready() -> bool:
    """Ollama: it answers and the embedding model is pulled. Hosted API: a key is configured."""
    if settings.llm_provider != "ollama":
        return bool(settings.llm_api_key)
    try:
        tags = httpx.get(f"{settings.ollama_url}/api/tags", timeout=5).json()
    except (httpx.HTTPError, ValueError):
        return False
    m = settings.embed_model
    return any(t["name"] == m or t["name"].startswith(m + ":") for t in tags.get("models", []))


def to_vector_literal(v: list[float]) -> str:
    """A vector in pgvector's text form '[0.1,0.2,...]', to pass into SQL as ::vector."""
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


HYBRID_SQL = """
WITH q AS (
    SELECT %(v)s::vector AS v,
           to_tsquery('english', replace(plainto_tsquery('english', %(q)s)::text, '&', '|')) AS t
),
vec AS (
    SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> q.v) AS rnk
    FROM document_chunks c JOIN documents d ON d.id = c.document_id, q
    WHERE d.status = 'ready'
    ORDER BY c.embedding <=> q.v
    LIMIT %(n)s
),
kw AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.content_tsv, q.t) DESC) AS rnk
    FROM document_chunks c JOIN documents d ON d.id = c.document_id, q
    WHERE d.status = 'ready' AND q.t IS NOT NULL AND c.content_tsv @@ q.t
    ORDER BY ts_rank_cd(c.content_tsv, q.t) DESC
    LIMIT %(n)s
),
fused AS (
    SELECT id, sum(1.0 / (%(rrf)s + rnk)) AS score
    FROM (SELECT * FROM vec UNION ALL SELECT * FROM kw) s
    GROUP BY id
)
SELECT d.id AS document_id, d.title, d.filename, c.page, c.section, c.chunk_index, c.content,
       round(f.score::numeric, 4) AS score,
       round((1 - (c.embedding <=> (SELECT v FROM q)))::numeric, 3) AS similarity
FROM fused f
JOIN document_chunks c ON c.id = f.id
JOIN documents d ON d.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT %(k)s
"""


def search(query: str, k: int | None = None) -> list[dict]:
    """Top-k chunks for a question from ready documents, ranked by HYBRID_SQL.

    Returns [] without calling the embedder when nothing is indexed yet.
    """
    k = k or settings.rag_top_k
    with rw().connection() as conn:
        ready = conn.execute(
            "SELECT count(*) AS n FROM documents WHERE status = 'ready'").fetchone()["n"]
        if not ready:
            return []
        vec = to_vector_literal(embed_query(query))
        return conn.execute(HYBRID_SQL, {"v": vec, "q": query, "n": CANDIDATES, "rrf": RRF_K,
                                         "k": k}).fetchall()
