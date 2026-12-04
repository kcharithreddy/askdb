"""Index store: build, persist and load everything the agent needs per target database.

Layout::

    data/indexes/<db_id>/current            -> name of the active version directory
    data/indexes/<db_id>/<schema_hash>/schema.json
    data/indexes/<db_id>/<schema_hash>/values.json
    data/indexes/<db_id>/<schema_hash>/vectors.npy + vectors.json (embedder name)

Re-indexing is skipped when the schema hash has not changed (unless forced).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from app.config import get_settings
from app.retrieval.documents import schema_documents
from app.retrieval.embedders import Embedder, make_embedder
from app.retrieval.hybrid import SchemaRetriever
from app.schema.connection import TargetConfig, load_configs
from app.schema.graph import SchemaGraph
from app.schema.introspect import introspect
from app.schema.models import Schema
from app.schema.values import ValueEntry, ValueLinker, build_value_index

log = logging.getLogger(__name__)


@dataclass
class DatabaseIndex:
    cfg: TargetConfig
    schema: Schema
    retriever: SchemaRetriever
    graph: SchemaGraph
    linker: ValueLinker
    version: str
    indexed_at: float


def _version_dir(db_id: str, version: str) -> Path:
    return get_settings().index_dir / db_id / version


def build_index(cfg: TargetConfig, force: bool = False, embedder: Embedder | None = None) -> tuple[str, bool]:
    """Introspect + index one database. Returns (version, rebuilt?)."""
    settings = get_settings()
    schema = introspect(cfg, statement_timeout_ms=max(settings.statement_timeout_ms, 15000))
    version = schema.structure_hash()
    vdir = _version_dir(cfg.id, version)
    current = get_settings().index_dir / cfg.id / "current"
    if vdir.exists() and (vdir / "schema.json").exists() and not force:
        current.write_text(version)
        return version, False
    vdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    (vdir / "schema.json").write_text(json.dumps(schema.to_dict(), default=str))
    values = build_value_index(cfg, schema)
    (vdir / "values.json").write_text(json.dumps([asdict(v) for v in values]))
    embedder = embedder or make_embedder(settings.embedder, settings.embedder_model)
    docs = schema_documents(schema)
    embedder.fit([d for _, d in docs])
    vecs = embedder.embed([d for _, d in docs]) if docs else np.zeros((0, 1), dtype=np.float32)
    np.save(vdir / "vectors.npy", vecs)
    (vdir / "vectors.json").write_text(json.dumps({"embedder": embedder.name, "tables": [n for n, _ in docs]}))
    current.write_text(version)
    log.info("indexed %s (%d tables, %d values) in %.1fs", cfg.id, len(schema.tables), len(values), time.time() - t0)
    return version, True


def load_index(cfg: TargetConfig, embedder: Embedder | None = None) -> DatabaseIndex:
    settings = get_settings()
    current = settings.index_dir / cfg.id / "current"
    if not current.exists():
        build_index(cfg)
    version = current.read_text().strip()
    vdir = _version_dir(cfg.id, version)
    schema = Schema.from_dict(json.loads((vdir / "schema.json").read_text()))
    values = [ValueEntry(**v) for v in json.loads((vdir / "values.json").read_text())]
    docs = schema_documents(schema)
    embedder = embedder or make_embedder(settings.embedder, settings.embedder_model)
    meta = json.loads((vdir / "vectors.json").read_text())
    vecs = None
    if meta.get("embedder") == embedder.name and meta.get("tables") == [n for n, _ in docs]:
        embedder.fit([d for _, d in docs])  # tf-idf needs its vocabulary; no-op for neural embedders
        vecs = np.load(vdir / "vectors.npy")
    retriever = SchemaRetriever(docs, embedder, vecs)
    return DatabaseIndex(
        cfg=cfg,
        schema=schema,
        retriever=retriever,
        graph=SchemaGraph(schema),
        linker=ValueLinker(values),
        version=version,
        indexed_at=(vdir / "schema.json").stat().st_mtime,
    )


class Registry:
    """Process-wide cache of loaded indexes."""

    def __init__(self, configs: dict[str, TargetConfig] | None = None):
        self._configs = configs
        self._cache: dict[str, DatabaseIndex] = {}
        self._lock = threading.Lock()

    @property
    def configs(self) -> dict[str, TargetConfig]:
        if self._configs is None:
            self._configs = load_configs()
        return self._configs

    def get(self, db_id: str) -> DatabaseIndex:
        if db_id not in self.configs:
            raise KeyError(db_id)
        with self._lock:
            if db_id not in self._cache:
                self._cache[db_id] = load_index(self.configs[db_id])
            return self._cache[db_id]

    def reindex(self, db_id: str, force: bool = False) -> tuple[str, bool]:
        version, rebuilt = build_index(self.configs[db_id], force=force)
        with self._lock:
            self._cache.pop(db_id, None)
        return version, rebuilt


_registry: Registry | None = None


def get_registry() -> Registry:
    global _registry
    if _registry is None:
        _registry = Registry()
    return _registry


def set_registry(reg: Registry | None) -> None:
    global _registry
    _registry = reg
