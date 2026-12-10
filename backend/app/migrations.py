"""Idempotent schema additions, applied at API and worker startup.

db/init/*.sql only runs when the Postgres volume is first created; these statements
bring an existing database up to date too. Safe to run any number of times, from
several processes at once (serialised by an advisory lock).
"""

from .db import rw

MIGRATIONS = [
    # Stage 2b: document pipeline
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS sha256 TEXT",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS size_bytes BIGINT",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS pages INT",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload'",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 0",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS chunks_embedded INT NOT NULL DEFAULT 0",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS status_changed_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    "CREATE UNIQUE INDEX IF NOT EXISTS documents_sha256_uq ON documents (sha256)",
    "CREATE INDEX IF NOT EXISTS documents_status_idx ON documents (status, status_changed_at)",
    # Keyword side of hybrid search
    """ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS content_tsv tsvector
       GENERATED ALWAYS AS (to_tsvector('english', coalesce(section, '') || ' ' || content)) STORED""",
    "CREATE INDEX IF NOT EXISTS document_chunks_tsv_idx ON document_chunks USING gin (content_tsv)",
    # Stage 4: conversation memory
    """CREATE TABLE IF NOT EXISTS conversations (
           id          UUID PRIMARY KEY,
           manager_id  INT NOT NULL REFERENCES employees(id),
           title       TEXT NOT NULL,
           created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
           updated_at  TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS conversations_manager_idx ON conversations (manager_id, updated_at DESC)",
    """CREATE TABLE IF NOT EXISTS conversation_messages (
           id              BIGSERIAL PRIMARY KEY,
           conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
           role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
           content         TEXT NOT NULL,
           facts           TEXT,            -- compact tool results, fed back for follow-ups
           payload         JSONB,           -- steps, charts, actions, citations (for the UI)
           created_at      TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS conversation_messages_conv_idx ON conversation_messages (conversation_id, id)",
    # Stage 4: "my team" / "my org" in SQL. SECURITY INVOKER, so hr_readonly's grants apply.
    """CREATE OR REPLACE FUNCTION reports_of(mgr INT, direct_only BOOLEAN DEFAULT TRUE)
       RETURNS SETOF INT LANGUAGE sql STABLE AS $$
           WITH RECURSIVE r AS (
               SELECT id FROM employees WHERE manager_id = mgr AND is_active
               UNION ALL
               SELECT e.id FROM employees e JOIN r ON e.manager_id = r.id
               WHERE NOT direct_only AND e.is_active)
           SELECT id FROM r
       $$""",
]


def ensure_schema() -> None:
    """Run every MIGRATIONS statement in one transaction.

    The advisory lock makes the API, worker and MCP server take turns when they
    start at the same time.
    """
    with rw().connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(727002)")
        for stmt in MIGRATIONS:
            conn.execute(stmt)
