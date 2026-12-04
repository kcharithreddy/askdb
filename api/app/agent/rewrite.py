"""Rewrite follow-up questions ("and only for 2025?") into standalone questions."""

from __future__ import annotations

from app.agent.prompt import REWRITE_SCHEMA, build_rewrite_prompt
from app.llm.gateway import LLMGateway, LLMResponse


def needs_rewrite(history: list[dict]) -> bool:
    return any(h.get("role") == "user" for h in history)


def rewrite_question(llm: LLMGateway, history: list[dict], question: str) -> tuple[str, LLMResponse | None]:
    if not needs_rewrite(history):
        return question, None
    system, user = build_rewrite_prompt(history, question)
    resp = llm.complete_json(system, user, REWRITE_SCHEMA, max_tokens=1024)
    out = str(resp.data.get("standalone_question") or "").strip()
    return (out or question), resp
