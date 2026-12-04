"""Few-shot library: verified question -> SQL pairs, retrieved by similarity to the question."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from app.retrieval.documents import tokenize

ExampleProvider = Callable[[str, str, int], list[dict]]  # (db_id, question, k) -> [{"question","sql"}]


class ExampleIndex:
    """TF-IDF cosine similarity over example questions, per database.

    (BM25's IDF goes negative on tiny collections, e.g. a library with one example, so a
    smoothed TF-IDF is used here.)
    """

    def __init__(self, examples: list[dict]):
        self.by_db: dict[str, list[dict]] = {}
        for e in examples:
            self.by_db.setdefault(e["db_id"], []).append(e)
        self._vec: dict[str, tuple[TfidfVectorizer, np.ndarray]] = {}
        for db, exs in self.by_db.items():
            vec = TfidfVectorizer(tokenizer=tokenize, lowercase=False, token_pattern=None, smooth_idf=True)
            m = vec.fit_transform([e["question"] for e in exs])
            self._vec[db] = (vec, m)

    def similar(self, db_id: str, question: str, k: int = 3) -> list[dict]:
        exs = self.by_db.get(db_id)
        if not exs:
            return []
        vec, m = self._vec[db_id]
        scores = (m @ vec.transform([question]).T).toarray().ravel()
        order = sorted(range(len(exs)), key=lambda i: -scores[i])
        out = []
        for i in order:
            if scores[i] <= 0 or exs[i]["question"].strip().lower() == question.strip().lower():
                continue  # never show the model the exact question it is answering
            out.append({"question": exs[i]["question"], "sql": exs[i]["sql"]})
            if len(out) == k:
                break
        return out


def no_examples(db_id: str, question: str, k: int) -> list[dict]:
    return []
