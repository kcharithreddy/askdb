"""Text embedders for dense retrieval.

- ``bge``    : sentence-transformers ``BAAI/bge-small-en-v1.5`` (local, best quality; needs the
               model weights from Hugging Face on first use).
- ``openai`` : ``text-embedding-3-small`` through the OpenAI API.
- ``tfidf``  : character n-gram TF-IDF fitted on the schema documents. No downloads, no API;
               a weaker, "meaning-light" fallback that still catches partial word overlap.

``auto`` picks bge if it loads, else openai if a key is set, else tfidf.
"""

from __future__ import annotations

import logging
import os
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str

    def fit(self, docs: list[str]) -> None: ...
    def embed(self, texts: list[str], is_query: bool = False) -> np.ndarray: ...


def _normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return m / norms


class TfidfEmbedder:
    name = "tfidf-char"

    def __init__(self):
        from sklearn.feature_extraction.text import TfidfVectorizer

        self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, min_df=1)
        self._fitted = False

    def fit(self, docs: list[str]) -> None:
        self.vec.fit(docs)
        self._fitted = True

    def embed(self, texts: list[str], is_query: bool = False) -> np.ndarray:
        if not self._fitted:
            self.fit(texts)
        return _normalize(self.vec.transform(texts).toarray().astype(np.float32))


class BgeEmbedder:
    def __init__(self, model_name: str):
        from sentence_transformers import SentenceTransformer  # optional dependency

        self.model = SentenceTransformer(model_name)
        self.name = model_name

    def fit(self, docs: list[str]) -> None:
        return None

    def embed(self, texts: list[str], is_query: bool = False) -> np.ndarray:
        if is_query:  # bge recommends an instruction prefix for queries
            texts = ["Represent this sentence for searching relevant passages: " + t for t in texts]
        return np.asarray(self.model.encode(texts, normalize_embeddings=True), dtype=np.float32)


class OpenAIEmbedder:
    name = "text-embedding-3-small"

    def __init__(self):
        from openai import OpenAI

        self.client = OpenAI()

    def fit(self, docs: list[str]) -> None:
        return None

    def embed(self, texts: list[str], is_query: bool = False) -> np.ndarray:
        resp = self.client.embeddings.create(model=self.name, input=texts)
        return _normalize(np.asarray([d.embedding for d in resp.data], dtype=np.float32))


def make_embedder(kind: str = "auto", model_name: str = "BAAI/bge-small-en-v1.5") -> Embedder:
    if kind in ("bge", "auto"):
        try:
            return BgeEmbedder(model_name)
        except Exception as e:  # noqa: BLE001
            if kind == "bge":
                raise
            log.info("bge embedder unavailable (%s); falling back", e.__class__.__name__)
    if kind == "openai" or (kind == "auto" and os.environ.get("OPENAI_API_KEY")):
        return OpenAIEmbedder()
    return TfidfEmbedder()
