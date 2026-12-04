"""Response cache keyed by hash(provider, model, settings, prompt).

Generation is deterministic enough at low temperature that eval re-runs and repeated
questions can reuse answers. Backends: Redis, a local SQLite file, or memory.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Protocol


def cache_key(*parts) -> str:
    return "askdb:llm:" + hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class Cache(Protocol):
    def get(self, key: str) -> dict | None: ...
    def set(self, key: str, value: dict) -> None: ...


class NullCache:
    def get(self, key):
        return None

    def set(self, key, value):
        return None


class MemoryCache:
    def __init__(self):
        self._d: dict[str, dict] = {}

    def get(self, key):
        return self._d.get(key)

    def set(self, key, value):
        self._d[key] = value


class DiskCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT)")
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            row = self._conn.execute("SELECT v FROM cache WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set(self, key, value):
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, json.dumps(value)))
            self._conn.commit()


class RedisCache:
    def __init__(self, client, ttl_s: int = 7 * 24 * 3600):
        self.r = client
        self.ttl = ttl_s

    def get(self, key):
        try:
            v = self.r.get(key)
        except Exception:  # noqa: BLE001 - a cache outage must not break answering
            return None
        return json.loads(v) if v else None

    def set(self, key, value):
        try:
            self.r.set(key, json.dumps(value), ex=self.ttl)
        except Exception:  # noqa: BLE001
            pass
