"""Settings, read from environment variables (see .env.example)."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # Owner role: used for approvals and documents. Never handed to the LLM.
    """All runtime settings, each read from an environment variable at import time.

    The second argument of os.getenv() is the default when the variable is unset.
    frozen=True: settings can't be changed while the process runs.
    """
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://teampilot:teampilot@localhost:5432/teampilot")
    # Read-only role: the only connection the run_sql / make_chart tools use.
    readonly_database_url: str = os.getenv(
        "READONLY_DATABASE_URL", "postgresql://hr_readonly:readonly_pw@localhost:5432/teampilot")

    # "ollama": local Ollama. "openai": any OpenAI-compatible hosted API (Gemini, OpenAI,
    # OpenRouter, ...) at LLM_BASE_URL, authenticated with LLM_API_KEY.
    llm_provider: str = os.getenv("LLM_PROVIDER", "ollama")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    ollama_url: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
    chat_model: str = os.getenv("CHAT_MODEL", "qwen2.5:3b")
    embed_model: str = os.getenv("EMBED_MODEL", "nomic-embed-text")
    num_ctx: int = int(os.getenv("NUM_CTX", "8192"))
    llm_timeout_s: float = float(os.getenv("LLM_TIMEOUT_S", "180"))

    tz_name: str = os.getenv("TZ_NAME", "Asia/Kolkata")

    sql_timeout_ms: int = int(os.getenv("SQL_TIMEOUT_MS", "5000"))
    sql_row_limit: int = int(os.getenv("SQL_ROW_LIMIT", "200"))      # rows returned to the UI
    sql_rows_to_llm: int = int(os.getenv("SQL_ROWS_TO_LLM", "40"))   # rows shown to the model
    max_agent_steps: int = int(os.getenv("MAX_AGENT_STEPS", "8"))
    rag_top_k: int = int(os.getenv("RAG_TOP_K", "5"))

    # Documents / RAG pipeline (stage 2b)
    kafka_bootstrap: str = os.getenv("KAFKA_BOOTSTRAP", "localhost:29092")
    kafka_topic: str = os.getenv("KAFKA_TOPIC", "document-uploaded")
    kafka_group: str = os.getenv("KAFKA_GROUP", "rag-worker")
    upload_dir: str = os.getenv("UPLOAD_DIR", "./uploads")
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "25"))
    embed_batch: int = int(os.getenv("EMBED_BATCH", "16"))
    # A document stuck in 'uploaded'/'processing' longer than this is picked up again.
    stuck_after_s: int = int(os.getenv("STUCK_AFTER_S", "300"))

    cors_origins: str = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000")


settings = Settings()
