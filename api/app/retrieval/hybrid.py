"""Schema retriever: BM25 + dense search, fused with Reciprocal Rank Fusion, adaptive cutoff."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from rank_bm25 import BM25Okapi

from app.retrieval.documents import tokenize
from app.retrieval.embedders import Embedder

RRF_K = 60


@dataclass
class ScoredTable:
    table: str
    score: float  # relevance in [0, 1]: mean of the normalized BM25 / dense scores (used for the cutoff)
    bm25_rank: int | None = None
    dense_rank: int | None = None
    rrf: float = 0.0  # fused RRF score (used for the order)


def rrf(rankings: list[list[str]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal Rank Fusion: score(d) = sum over rankings of 1 / (k + rank)."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def adaptive_cutoff(ranked: list[ScoredTable], min_k: int, max_k: int, rel_threshold: float) -> list[ScoredTable]:
    """Walk the RRF order; keep the first ``min_k`` tables, then any table whose relevance is
    at least ``rel_threshold`` x the best relevance, up to ``max_k`` tables.

    RRF scores are too flat to threshold (rank 1 = 1/61, rank 10 = 1/70), so the cutoff
    uses the normalized underlying scores instead.
    """
    if not ranked:
        return []
    top = max(st.score for st in ranked) or 1.0
    out: list[ScoredTable] = []
    for i, st in enumerate(ranked):
        if len(out) >= max_k:
            break
        if i < min_k or st.score >= rel_threshold * top:
            out.append(st)
    return out


def _normalize(scores: dict[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    lo, hi = min(scores.values()), max(scores.values())
    if hi - lo < 1e-12:
        return {k: 1.0 for k in scores}
    return {k: (v - lo) / (hi - lo) for k, v in scores.items()}


class SchemaRetriever:
    def __init__(self, docs: list[tuple[str, str]], embedder: Embedder | None, doc_vectors: np.ndarray | None = None):
        self.names = [n for n, _ in docs]
        self.texts = [t for _, t in docs]
        self.bm25 = BM25Okapi([tokenize(t) for t in self.texts]) if docs else None
        self.embedder = embedder
        self.doc_vectors = doc_vectors
        if embedder is not None and doc_vectors is None and docs:
            embedder.fit(self.texts)
            self.doc_vectors = embedder.embed(self.texts)

    # ----------------------------------------------------------- single rankers
    def rank_bm25(self, query: str) -> list[tuple[str, float]]:
        if not self.bm25:
            return []
        scores = self.bm25.get_scores(tokenize(query))
        order = np.argsort(-scores)
        return [(self.names[i], float(scores[i])) for i in order if scores[i] > 0]

    def rank_dense(self, query: str) -> list[tuple[str, float]]:
        if self.embedder is None or self.doc_vectors is None or not len(self.names):
            return []
        q = self.embedder.embed([query], is_query=True)[0]
        sims = self.doc_vectors @ q
        order = np.argsort(-sims)
        return [(self.names[i], float(sims[i])) for i in order]

    # ------------------------------------------------------------------- fused
    def rank(self, query: str, mode: str = "hybrid", boost: list[str] | None = None) -> list[ScoredTable]:
        """Full ranking of all tables. ``boost``: tables to add as an extra RRF ranking
        (e.g. tables whose *values* matched the question)."""
        bm = self.rank_bm25(query) if mode in ("bm25", "hybrid") else []
        de = self.rank_dense(query) if mode in ("dense", "hybrid") else []
        bm_names, de_names = [n for n, _ in bm], [n for n, _ in de]
        rankings = [r for r in (bm_names, de_names) if r]
        if boost:
            rankings.append(list(dict.fromkeys(boost)))
        fused = rrf(rankings)
        if not fused:
            return []
        bm_pos = {n: i + 1 for i, n in enumerate(bm_names)}
        de_pos = {n: i + 1 for i, n in enumerate(de_names)}
        # relevance = mean of available normalized scores (missing from BM25 = 0)
        parts = []
        if mode in ("bm25", "hybrid") and bm:
            parts.append(_normalize({n: s for n, s in bm} | {n: 0.0 for n in self.names if n not in bm_pos}))
        if mode in ("dense", "hybrid") and de:
            parts.append(_normalize(dict(de)))
        boosted = set(boost or [])
        ranked = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))
        out = []
        for n, f in ranked:
            rel = sum(p.get(n, 0.0) for p in parts) / len(parts) if parts else 1.0
            if n in boosted:  # a value match is strong evidence the table is needed
                rel = max(rel, 1.0)
            out.append(ScoredTable(n, rel, bm_pos.get(n), de_pos.get(n), f))
        return out

    def retrieve(self, query: str, mode: str = "hybrid", min_k: int = 2, max_k: int = 8,
                 rel_threshold: float = 0.5, boost: list[str] | None = None) -> list[ScoredTable]:
        if mode == "none":
            return [ScoredTable(n, 1.0) for n in self.names]
        return adaptive_cutoff(self.rank(query, mode, boost), min_k, max_k, rel_threshold)
