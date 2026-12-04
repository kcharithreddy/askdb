"""SQL generation (single shot, or several candidates with result voting)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from app.agent.prompt import GENERATE_SCHEMA
from app.llm.gateway import LLMGateway, LLMResponse

MAX_TOKENS = 8192


@dataclass
class Generation:
    sql: str
    reasoning: str
    response: LLMResponse


def generate(llm: LLMGateway, system: str, user: str, use_cache: bool = True) -> Generation:
    resp = llm.complete_json(system, user, GENERATE_SCHEMA, max_tokens=MAX_TOKENS, use_cache=use_cache)
    sql = str(resp.data.get("sql") or "").strip()
    if sql.startswith("```"):
        sql = sql.strip("`").removeprefix("sql").strip()
    return Generation(sql=sql, reasoning=str(resp.data.get("reasoning") or ""), response=resp)


def result_signature(columns: list[str], rows: list[list]) -> tuple:
    """Order-insensitive fingerprint of a result, for self-consistency voting."""
    return (len(columns), tuple(sorted(Counter(tuple(map(repr, r)) for r in rows).items())))


def vote(signatures: list[tuple | None]) -> int | None:
    """Index of a candidate in the largest group of identical results (first wins ties)."""
    valid = [(i, s) for i, s in enumerate(signatures) if s is not None]
    if not valid:
        return None
    counts = Counter(s for _, s in valid)
    best = max(counts.values())
    for i, s in valid:
        if counts[s] == best:
            return i
    return None
