"""Target database configuration and read-only connections.

Target databases are declared in ``databases.yaml``. The file holds only the *name*
of the environment variable carrying a connection string (``connection_env``), never
the password itself.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.config import REPO_ROOT, get_settings


@dataclass
class TargetConfig:
    id: str
    name: str
    dialect: str  # sqlite | postgres
    path: str | None = None  # sqlite file
    connection_env: str | None = None  # env var holding a postgres URL
    schemas: list[str] = field(default_factory=lambda: ["public"])
    allowed_tables: list[str] | None = None
    blocked_columns: list[str] = field(default_factory=list)  # "table.column"
    glossary: dict[str, str] = field(default_factory=dict)  # semantic layer
    descriptions: dict[str, str] = field(default_factory=dict)  # "table" / "table.column" -> text
    evidence_supported: bool = False

    @property
    def sqlite_path(self) -> Path:
        assert self.path
        p = Path(self.path)
        return p if p.is_absolute() else REPO_ROOT / p

    @property
    def connection_ref(self) -> str:
        return self.connection_env or f"file:{self.path}"

    def postgres_url(self) -> str:
        if not self.connection_env:
            raise ValueError(f"database {self.id}: connection_env is required for postgres")
        url = os.environ.get(self.connection_env)
        if not url:
            raise RuntimeError(f"database {self.id}: environment variable {self.connection_env} is not set")
        return url

    def is_blocked(self, table: str, column: str) -> bool:
        key = f"{table}.{column}".lower()
        return any(key == b.lower() for b in self.blocked_columns)

    def is_table_allowed(self, table: str) -> bool:
        if self.allowed_tables is None:
            return True
        return table.lower() in {t.lower() for t in self.allowed_tables}


def load_configs(path: Path | None = None) -> dict[str, TargetConfig]:
    path = path or get_settings().databases_file
    if not Path(path).exists():
        return {}
    raw = yaml.safe_load(Path(path).read_text()) or {}
    out: dict[str, TargetConfig] = {}
    for item in raw.get("databases", []):
        cfg = TargetConfig(**item)
        out[cfg.id] = cfg
    return out


def open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    """Open SQLite in read-only mode *and* with query_only, so writes are impossible."""
    if not path.exists():
        raise FileNotFoundError(path)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


def open_postgres_readonly(url: str, statement_timeout_ms: int) -> Any:
    import psycopg

    conn = psycopg.connect(url, autocommit=False, connect_timeout=5)
    conn.read_only = True  # every transaction is BEGIN READ ONLY
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
        cur.execute("SET idle_in_transaction_session_timeout = 10000")
    conn.commit()
    return conn
