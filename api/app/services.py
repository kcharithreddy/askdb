"""Process-wide services: the agent, the few-shot library and run persistence."""

from __future__ import annotations

import threading
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.examples import ExampleIndex
from app.agent.machine import Agent, AgentConfig
from app.agent.state import AgentState
from app.config import get_settings
from app.db.models import Database, Example, Message, Run, RunStep
from app.db.session import session_factory
from app.llm.gateway import LLMGateway, make_gateway
from app.schema.registry import get_registry


class ExampleLibrary:
    """Verified examples from the app DB, indexed for similarity search; rebuilt on change."""

    def __init__(self):
        self._index: ExampleIndex | None = None
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        with self._lock:
            self._index = None

    def __call__(self, db_id: str, question: str, k: int) -> list[dict]:
        with self._lock:
            if self._index is None:
                with session_factory()() as db:
                    rows = db.scalars(select(Example).where(Example.verified.is_(True))).all()
                    self._index = ExampleIndex([{"db_id": e.database_id, "question": e.question, "sql": e.sql}
                                                for e in rows])
            idx = self._index
        return idx.similar(db_id, question, k)


_lock = threading.Lock()
_llm: LLMGateway | None = None
_agent: Agent | None = None
examples = ExampleLibrary()


def get_llm() -> LLMGateway:
    global _llm
    with _lock:
        if _llm is None:
            _llm = make_gateway()
        return _llm


def set_llm(llm: LLMGateway | None) -> None:
    """Swap the LLM (tests)."""
    global _llm, _agent
    with _lock:
        _llm, _agent = llm, None


def get_agent() -> Agent:
    global _agent
    llm = get_llm()
    with _lock:
        if _agent is None:
            _agent = Agent(get_registry(), llm, AgentConfig.from_settings(), examples=examples)
        return _agent


def sync_databases(db: Session) -> None:
    """Mirror databases.yaml into the `databases` table."""
    reg = get_registry()
    for cfg in reg.configs.values():
        row = db.get(Database, cfg.id) or Database(id=cfg.id)
        row.name, row.dialect, row.connection_ref = cfg.name, cfg.dialect, cfg.connection_ref
        db.merge(row)
    db.commit()


def mark_indexed(db: Session, db_id: str, version: str) -> None:
    row = db.get(Database, db_id)
    if row:
        row.schema_hash, row.indexed_at = version, datetime.now(UTC)
        db.commit()


def save_run(db: Session, state: AgentState, user_id: int | None, message_id: int | None) -> Run:
    record = state.to_record()
    preview = None
    if state.result:
        preview = {k: state.result[k] for k in ("columns", "row_count", "truncated")}
        preview["rows"] = state.result["rows"][:50]
    run = Run(
        id=state.run_id, message_id=message_id, user_id=user_id, database_id=state.db_id,
        question=state.question, standalone_question=state.standalone_question, final_sql=state.final_sql,
        status=state.status, failure=state.failure, attempts=len(state.sql_attempts), repairs=state.repairs,
        tokens=state.tokens, cost_usd=state.cost_usd, latency_ms=record["total_ms"],
        model=get_settings().llm_model, summary=state.summary, result_preview=preview,
        record={k: v for k, v in record.items() if k not in ("result", "step_log")},
    )
    durations = state.latency_ms
    for s in state.step_log:
        run.steps.append(RunStep(step=s["step"], input_json=_jsonable(s["input"]), output_json=_jsonable(s["output"]),
                                 duration_ms=durations.get(s["step"], 0.0)))
    db.add(run)
    db.commit()
    return run


def history_for(db: Session, conversation_id: str, limit: int = 6) -> list[dict]:
    msgs = db.scalars(select(Message).where(Message.conversation_id == conversation_id)
                      .order_by(Message.id.desc()).limit(limit)).all()
    return [{"role": m.role, "content": m.content} for m in reversed(msgs)]


def _jsonable(v):
    import json

    return json.loads(json.dumps(v, default=str))
