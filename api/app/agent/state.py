"""The state object passed between agent steps and saved per run for debugging."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date


@dataclass
class SQLAttempt:
    sql: str
    source: str  # generate | repair | candidate
    guard_ok: bool | None = None
    error: dict | None = None  # {"stage": guard|execute|check, "type": ..., "message": ...}
    row_count: int | None = None


@dataclass
class AgentState:
    question: str
    db_id: str
    today: date
    history: list[dict] = field(default_factory=list)  # [{"role": "user"|"assistant", "content": str}]
    evidence: str = ""  # BIRD-style hint / business definition supplied with the question
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    standalone_question: str = ""
    candidate_tables: list[dict] = field(default_factory=list)  # [{"table", "score", ...}]
    selected_tables: list[str] = field(default_factory=list)
    bridge_tables: list[str] = field(default_factory=list)
    join_paths: list[str] = field(default_factory=list)
    matched_values: list[dict] = field(default_factory=list)
    date_ranges: list[dict] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)

    sql_attempts: list[SQLAttempt] = field(default_factory=list)
    repairs: int = 0
    check_repairs: int = 0
    final_sql: str | None = None
    result: dict | None = None
    warnings: list[str] = field(default_factory=list)
    chart: dict | None = None
    summary: str | None = None
    explanation: str | None = None

    status: str = "running"  # running | ok | gave_up | error
    failure: str | None = None
    tokens: int = 0
    cost_usd: float = 0.0
    llm_calls: list[dict] = field(default_factory=list)
    latency_ms: dict[str, float] = field(default_factory=dict)
    started: float = field(default_factory=time.perf_counter)
    events: list[dict] = field(default_factory=list)
    step_log: list[dict] = field(default_factory=list)  # [{"step", "input", "output", "duration_ms"}]

    @property
    def current_sql(self) -> str | None:
        return self.sql_attempts[-1].sql if self.sql_attempts else None

    @property
    def elapsed_s(self) -> float:
        return time.perf_counter() - self.started

    def emit(self, event: str, **data) -> None:
        self.events.append({"event": event, "data": data})

    def add_usage(self, usage: dict) -> None:
        self.llm_calls.append(usage)
        self.tokens += usage["input_tokens"] + usage["output_tokens"]
        self.cost_usd += usage["cost_usd"]

    def to_record(self) -> dict:
        d = asdict(self)
        for k in ("events", "started"):
            d.pop(k, None)
        d["today"] = self.today.isoformat()
        d["total_ms"] = round(self.elapsed_s * 1000, 1)
        return d
