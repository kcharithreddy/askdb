"""Application settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="ASKDB_", extra="ignore")

    # --- App DB (users, conversations, runs, feedback) -------------------------
    app_database_url: str = f"sqlite:///{REPO_ROOT / 'data' / 'app.db'}"

    # --- Target databases (the data users ask about) ---------------------------
    databases_file: Path = REPO_ROOT / "databases.yaml"
    index_dir: Path = REPO_ROOT / "data" / "indexes"

    # --- Redis (LLM cache, rate limits); empty = in-process fallback ----------
    redis_url: str = ""

    # --- Auth --------------------------------------------------------------------
    jwt_secret: str = "change-me-in-production"
    jwt_ttl_minutes: int = 60 * 12
    admin_email: str = "admin@askdb.local"
    admin_password: str = "admin"
    rate_limit_per_minute: int = 20

    # --- LLM ---------------------------------------------------------------------
    llm_provider: str = "anthropic"  # anthropic | openai | ollama | fake
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"  # Anthropic effort: low | medium | high | xhigh | max
    llm_timeout_s: float = 60.0
    llm_cache: str = "auto"  # auto | redis | disk | memory | off
    llm_cache_path: Path = REPO_ROOT / "data" / "llm_cache.sqlite"
    ollama_url: str = "http://localhost:11434"
    fake_llm_script: Path | None = None  # JSON file of scripted responses (tests/e2e only)

    # --- Retrieval ---------------------------------------------------------------
    embedder: str = "auto"  # auto | bge | openai | tfidf
    embedder_model: str = "BAAI/bge-small-en-v1.5"
    retrieval_mode: str = "hybrid"  # none | bm25 | dense | hybrid
    retrieval_min_tables: int = 2
    retrieval_max_tables: int = 8
    retrieval_rel_threshold: float = 0.5

    # --- Agent limits --------------------------------------------------------------
    max_repairs: int = 3
    max_question_seconds: float = 20.0
    max_tokens_per_question: int = 60_000
    n_candidates: int = 1  # >1 = self-consistency voting
    use_join_graph: bool = True
    use_value_linking: bool = True
    use_few_shot: bool = True
    use_repair: bool = True
    use_result_check: bool = True
    summarize_answers: bool = True

    # --- SQL execution safety ----------------------------------------------------
    max_rows: int = 1000
    statement_timeout_ms: int = 5000
    max_explain_cost: float = 5_000_000.0

    # --- Observability -------------------------------------------------------------
    otel_endpoint: str = Field(default="", description="OTLP/HTTP endpoint, e.g. http://jaeger:4318")
    cors_origins: str = "http://localhost:5173,http://localhost:8080"


@lru_cache
def get_settings() -> Settings:
    return Settings()
