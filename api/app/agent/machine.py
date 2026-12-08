"""The agent as an explicit state machine.

REWRITE -> RETRIEVE -> LINK -> GENERATE -> VALIDATE -> EXECUTE -> CHECK -> ANSWER -> END
                                   ^          |fail      |error     |suspicious
                                   +------ REPAIR <------+----------+   (at most max_repairs)
Any state: repairs exhausted, time limit or token budget exceeded -> GIVE_UP (honest failure).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, fields, replace
from datetime import date

from opentelemetry import trace

from app.agent import generate as gen
from app.agent.check import check_result
from app.agent.examples import ExampleProvider, no_examples
from app.agent.prompt import SUMMARY_SCHEMA, build_generate_prompt, build_summary_prompt
from app.agent.repair import describe_problem
from app.agent.rewrite import rewrite_question
from app.agent.state import AgentState, SQLAttempt
from app.answer.chart import suggest_chart
from app.config import Settings, get_settings
from app.llm.gateway import LLMError, LLMGateway
from app.observability import metrics, tracer
from app.schema.registry import DatabaseIndex, Registry
from app.schema.values import resolve_dates
from app.sql.executor import ExecError, Executor
from app.sql.guard import SQLGuard

log = logging.getLogger(__name__)

END = "END"


@dataclass(frozen=True)
class AgentConfig:
    retrieval_mode: str = "hybrid"  # none | bm25 | dense | hybrid
    min_tables: int = 3
    max_tables: int = 8
    rel_threshold: float = 0.5
    use_join_graph: bool = True
    use_value_linking: bool = True
    use_few_shot: bool = True
    use_repair: bool = True
    use_result_check: bool = True
    max_repairs: int = 3
    max_check_repairs: int = 1
    n_candidates: int = 1
    max_seconds: float = 20.0
    max_tokens: int = 60_000
    summarize: bool = True
    enforce_limit: bool = True
    max_rows: int = 1000
    statement_timeout_ms: int = 5000
    max_explain_cost: float | None = 5_000_000.0
    use_cache: bool = True
    few_shot_k: int = 3

    @classmethod
    def from_settings(cls, s: Settings | None = None, **overrides) -> AgentConfig:
        s = s or get_settings()
        base = cls(
            retrieval_mode=s.retrieval_mode, min_tables=s.retrieval_min_tables, max_tables=s.retrieval_max_tables,
            rel_threshold=s.retrieval_rel_threshold, use_join_graph=s.use_join_graph,
            use_value_linking=s.use_value_linking, use_few_shot=s.use_few_shot, use_repair=s.use_repair,
            use_result_check=s.use_result_check, max_repairs=s.max_repairs, n_candidates=s.n_candidates,
            max_seconds=s.max_question_seconds, max_tokens=s.max_tokens_per_question,
            summarize=s.summarize_answers, max_rows=s.max_rows, statement_timeout_ms=s.statement_timeout_ms,
            max_explain_cost=s.max_explain_cost,
        )
        valid = {f.name for f in fields(cls)}
        return replace(base, **{k: v for k, v in overrides.items() if k in valid})


class BudgetExceeded(Exception):
    pass


class Agent:
    def __init__(self, registry: Registry, llm: LLMGateway, config: AgentConfig | None = None,
                 examples: ExampleProvider | None = None):
        self.registry = registry
        self.llm = llm
        self.config = config or AgentConfig.from_settings()
        self.examples = examples or no_examples
        self._executors: dict[str, Executor] = {}

    # ================================================================== driving
    def run(self, question: str, db_id: str, history: list[dict] | None = None, today: date | None = None,
            evidence: str = "") -> AgentState:
        final = None
        for final in self.run_iter(question, db_id, history, today, evidence):  # noqa: B007
            pass
        return final

    def run_iter(self, question: str, db_id: str, history: list[dict] | None = None, today: date | None = None,
                 evidence: str = "") -> Iterator[AgentState]:
        """Yields the state after every step; new entries in ``state.events`` are the
        progress events to stream to the client."""
        state = AgentState(question=question.strip(), db_id=db_id, today=today or date.today(),
                           history=history or [], evidence=evidence)
        idx = self.registry.get(db_id)
        handlers = {
            "REWRITE": self.step_rewrite, "RETRIEVE": self.step_retrieve, "LINK": self.step_link,
            "GENERATE": self.step_generate, "VALIDATE": self.step_validate, "EXECUTE": self.step_execute,
            "CHECK": self.step_check, "REPAIR": self.step_repair, "ANSWER": self.step_answer,
            "GIVE_UP": self.step_give_up,
        }
        step = "REWRITE"
        # The root span is not attached to the current context: this generator may be resumed on
        # different threads (SSE streaming), so each step span is parented to it explicitly.
        span = tracer.start_span("askdb.run", attributes={"askdb.run_id": state.run_id, "askdb.db_id": db_id})
        parent_ctx = trace.set_span_in_context(span)
        try:
            while step != END:
                if step not in ("ANSWER", "GIVE_UP") and state.elapsed_s > self.config.max_seconds:
                    state.failure = f"time limit of {self.config.max_seconds:.0f}s reached"
                    step = "GIVE_UP"
                t0 = time.perf_counter()
                with tracer.start_as_current_span(f"askdb.step.{step.lower()}", context=parent_ctx):
                    try:
                        nxt = handlers[step](state, idx)
                    except BudgetExceeded as e:
                        state.failure = str(e)
                        nxt = "GIVE_UP"
                    except LLMError as e:
                        state.failure = f"LLM error ({e.kind}): {e}"
                        state.status = "error"
                        nxt = "GIVE_UP" if step != "GIVE_UP" else END
                dt = (time.perf_counter() - t0) * 1000
                state.latency_ms[step.lower()] = round(state.latency_ms.get(step.lower(), 0) + dt, 1)
                metrics.step_duration.labels(step=step.lower()).observe(dt / 1000)
                step = nxt
                yield state
        finally:
            span.set_attribute("askdb.status", state.status)
            span.end()
        metrics.runs_total.labels(status=state.status).inc()

    # ================================================================== helpers
    def _executor(self, idx: DatabaseIndex) -> Executor:
        ex = self._executors.get(idx.cfg.id)
        if ex is None:
            ex = Executor(idx.cfg, self.config.statement_timeout_ms, self.config.max_rows,
                          self.config.max_explain_cost if idx.cfg.dialect == "postgres" else None)
            self._executors[idx.cfg.id] = ex
        return ex

    def _guard(self, idx: DatabaseIndex) -> SQLGuard:
        return SQLGuard(idx.schema, idx.cfg.dialect, self.config.max_rows, self.config.enforce_limit)

    def _llm(self, state: AgentState, call):
        if state.tokens > self.config.max_tokens:
            raise BudgetExceeded(f"token budget of {self.config.max_tokens} exceeded")
        resp = call()
        state.add_usage(resp.usage())
        metrics.llm_tokens.labels(model=resp.model).inc(resp.input_tokens + resp.output_tokens)
        return resp

    def _log(self, state: AgentState, step: str, inp: dict, out: dict) -> None:
        state.step_log.append({"step": step, "input": inp, "output": out})

    def _prompt(self, state: AgentState, idx: DatabaseIndex, previous=None, candidate_index=None):
        return build_generate_prompt(
            question=state.standalone_question,
            schema=idx.schema,
            tables=state.selected_tables,
            dialect=idx.cfg.dialect,
            join_conditions=state.join_paths,
            value_hints=[m["hint"] for m in state.matched_values],
            date_hints=[d["hint"] for d in state.date_ranges],
            today=state.today.isoformat(),
            evidence=state.evidence,
            glossary=idx.cfg.glossary,
            examples=state.examples,
            previous=previous,
            candidate_index=candidate_index,
        )

    def _fail_or_repair(self, state: AgentState) -> str:
        if self.config.use_repair and state.repairs < self.config.max_repairs:
            return "REPAIR"
        last = state.sql_attempts[-1].error if state.sql_attempts else None
        state.failure = state.failure or (last or {}).get("message", "could not produce a valid query")
        return "GIVE_UP"

    # ==================================================================== steps
    def step_rewrite(self, state: AgentState, idx: DatabaseIndex) -> str:
        q, resp = rewrite_question(self.llm, state.history, state.question) if state.history else (state.question, None)
        if resp:
            state.add_usage(resp.usage())
        state.standalone_question = q
        state.emit("step", step="rewrite", standalone_question=q, changed=q != state.question)
        self._log(state, "rewrite", {"question": state.question, "history": len(state.history)}, {"question": q})
        return "RETRIEVE"

    def step_retrieve(self, state: AgentState, idx: DatabaseIndex) -> str:
        cfg = self.config
        boost = idx.linker.tables_for(state.standalone_question) if cfg.use_value_linking else None
        ranked = idx.retriever.retrieve(state.standalone_question, cfg.retrieval_mode, cfg.min_tables,
                                        cfg.max_tables, cfg.rel_threshold, boost=boost)
        state.candidate_tables = [
            {"table": r.table, "score": round(r.score, 3), "bm25_rank": r.bm25_rank, "dense_rank": r.dense_rank}
            for r in ranked
        ]
        state.emit("step", step="retrieve", tables=[r.table for r in ranked],
                   scores={r.table: round(r.score, 2) for r in ranked})
        self._log(state, "retrieve", {"mode": cfg.retrieval_mode, "boost": boost}, {"tables": state.candidate_tables})
        return "LINK"

    def step_link(self, state: AgentState, idx: DatabaseIndex) -> str:
        tables = [c["table"] for c in state.candidate_tables]
        if self.config.use_join_graph and self.config.retrieval_mode != "none":
            plan = idx.graph.connect(tables)
            state.selected_tables = plan.tables + plan.disconnected
            state.bridge_tables = plan.bridges
            state.join_paths = plan.conditions
        else:
            state.selected_tables = tables
            if self.config.use_join_graph:  # full schema: give every FK among the tables
                tset = set(tables)
                state.join_paths = [f.sql(idx.schema.dialect) for f in idx.schema.foreign_keys
                                    if f.table in tset and f.ref_table in tset]
        if self.config.use_value_linking:
            matches = idx.linker.link(state.standalone_question, allowed_tables=set(state.selected_tables))
            state.matched_values = [{"phrase": m.phrase, "table": m.table, "column": m.column, "value": m.value,
                                     "hint": m.sql_hint(idx.schema.dialect)} for m in matches]
        state.date_ranges = [{"phrase": d.phrase, "start": d.start.isoformat(), "end": d.end.isoformat(),
                              "hint": d.hint} for d in resolve_dates(state.standalone_question, state.today)]
        if self.config.use_few_shot:
            state.examples = self.examples(state.db_id, state.standalone_question, self.config.few_shot_k)
        state.emit("step", step="link", tables=state.selected_tables, bridges=state.bridge_tables,
                   joins=state.join_paths, values=[m["hint"] for m in state.matched_values],
                   dates=[d["hint"] for d in state.date_ranges], examples=len(state.examples))
        self._log(state, "link", {"tables": tables},
                  {"selected": state.selected_tables, "bridges": state.bridge_tables, "joins": state.join_paths,
                   "values": state.matched_values, "dates": state.date_ranges, "examples": state.examples})
        return "GENERATE"

    def step_generate(self, state: AgentState, idx: DatabaseIndex) -> str:
        n = max(1, self.config.n_candidates)
        if n == 1:
            system, user = self._prompt(state, idx)
            g = self._llm(state, lambda: gen.generate(self.llm, system, user, self.config.use_cache).response)
            sql_text = _sql_from(g)
            state.sql_attempts.append(SQLAttempt(sql=sql_text, source="generate"))
            state.emit("step", step="generate", sql=sql_text, reasoning=str(g.data.get("reasoning", "")))
            self._log(state, "generate", {"prompt_chars": len(user)}, {"sql": sql_text, "data": g.data})
            if not sql_text:
                state.sql_attempts[-1].error = {"stage": "generate", "type": "no_sql",
                                                "message": g.data.get("reasoning") or "the model returned no SQL"}
                state.failure = "The question can't be answered from this database: " + (
                    g.data.get("reasoning") or "no SQL produced")
                return "GIVE_UP"
            return "VALIDATE"

        # ---- self-consistency: n candidates, run all, majority vote on results
        guard, ex = self._guard(idx), self._executor(idx)
        sigs, cands = [], []
        for i in range(n):
            system, user = self._prompt(state, idx, candidate_index=i)
            g = self._llm(state, lambda u=user, s=system: gen.generate(self.llm, s, u, self.config.use_cache).response)
            sql_text = _sql_from(g)
            att = SQLAttempt(sql=sql_text, source="candidate")
            res = None
            gr = guard.check(sql_text) if sql_text else None
            if gr and gr.ok:
                att.sql, att.guard_ok = gr.sql, True
                try:
                    res = ex.run(gr.sql)
                    att.row_count = res.row_count
                except ExecError as e:
                    att.error = {"stage": "execute", **e.as_dict()}
            elif gr:
                att.guard_ok = False
                att.error = {"stage": "guard", "type": gr.issues[0].type, "message": gr.error_message}
            cands.append((att, res))
            sigs.append(gen.result_signature(res.columns, res.rows) if res else None)
        winner = gen.vote(sigs)
        state.emit("step", step="generate", candidates=[c[0].sql for c in cands], chosen=winner,
                   votes=sum(1 for s in sigs if winner is not None and s == sigs[winner]))
        for att, _ in cands:
            state.sql_attempts.append(att)
        if winner is None:
            # nothing ran: continue with the first candidate through the normal repair path
            first = cands[0][0]
            state.sql_attempts.append(SQLAttempt(sql=first.sql, source="generate"))
            return "VALIDATE" if first.sql else "GIVE_UP"
        att, res = cands[winner]
        state.sql_attempts.append(SQLAttempt(sql=att.sql, source="generate", guard_ok=True, row_count=res.row_count))
        state.final_sql = att.sql
        state.result = res.as_dict()
        return "CHECK"

    def step_validate(self, state: AgentState, idx: DatabaseIndex) -> str:
        att = state.sql_attempts[-1]
        gr = self._guard(idx).check(att.sql)
        att.guard_ok = gr.ok
        if not gr.ok:
            att.error = {"stage": "guard", "type": gr.issues[0].type, "message": gr.error_message}
            state.emit("step", step="validate", ok=False, issues=[i.as_dict() for i in gr.issues])
            self._log(state, "validate", {"sql": att.sql}, {"ok": False, "issues": [i.as_dict() for i in gr.issues]})
            return self._fail_or_repair(state)
        att.sql = gr.sql
        state.emit("step", step="validate", ok=True, limit_applied=gr.limit_applied, tables=gr.tables)
        self._log(state, "validate", {"sql": att.sql}, {"ok": True, "limit_applied": gr.limit_applied})
        return "EXECUTE"

    def step_execute(self, state: AgentState, idx: DatabaseIndex) -> str:
        att = state.sql_attempts[-1]
        try:
            res = self._executor(idx).run(att.sql)
        except ExecError as e:
            att.error = {"stage": "execute", **e.as_dict()}
            state.emit("step", step="execute", ok=False, error=e.as_dict())
            self._log(state, "execute", {"sql": att.sql}, {"ok": False, "error": e.as_dict()})
            if e.type == "connection":
                state.failure = e.message
                state.status = "error"
                return "GIVE_UP"
            return self._fail_or_repair(state)
        att.row_count = res.row_count
        state.final_sql = att.sql
        state.result = res.as_dict()
        state.emit("step", step="execute", ok=True, row_count=res.row_count, truncated=res.truncated,
                   duration_ms=round(res.duration_ms, 1))
        self._log(state, "execute", {"sql": att.sql}, {"ok": True, "row_count": res.row_count,
                                                        "duration_ms": res.duration_ms})
        return "CHECK"

    def step_check(self, state: AgentState, idx: DatabaseIndex) -> str:
        if not self.config.use_result_check:
            return "ANSWER"
        r = state.result
        notes = check_result(state.standalone_question, state.final_sql, idx.cfg.dialect, r["columns"], r["rows"],
                             r["row_count"], r["truncated"])
        state.emit("step", step="check", ok=not notes, notes=notes)
        self._log(state, "check", {"row_count": r["row_count"]}, {"notes": notes})
        if not notes:
            return "ANSWER"
        can_repair = (self.config.use_repair and state.repairs < self.config.max_repairs
                      and state.check_repairs < self.config.max_check_repairs)
        if can_repair:
            state.sql_attempts[-1].error = {"stage": "check", "type": "suspicious", "message": " ".join(notes)}
            state.check_repairs += 1
            return "REPAIR"
        state.warnings.extend(notes)  # answer anyway, but say what looks off
        return "ANSWER"

    def step_repair(self, state: AgentState, idx: DatabaseIndex) -> str:
        state.repairs += 1
        metrics.repairs_total.inc()
        previous = []
        for a in state.sql_attempts:
            if a.error and a.source != "candidate":
                previous.append({"sql": a.sql or "(empty)",
                                 "problem": describe_problem(a.error["stage"], a.error, idx.schema,
                                                             state.selected_tables)})
        previous = previous[-3:]
        last_error = state.sql_attempts[-1].error or {}
        system, user = self._prompt(state, idx, previous=previous)
        g = self._llm(state, lambda: gen.generate(self.llm, system, user, self.config.use_cache).response)
        sql_text = _sql_from(g)
        state.sql_attempts.append(SQLAttempt(sql=sql_text, source="repair"))
        state.emit("step", step="repair", attempt=state.repairs, error=last_error.get("message", ""), sql=sql_text)
        self._log(state, "repair", {"attempt": state.repairs, "previous": previous}, {"sql": sql_text})
        if not sql_text:
            state.failure = g.data.get("reasoning") or "the model could not fix the query"
            return "GIVE_UP"
        # a check-triggered repair that produces the identical SQL: accept the earlier answer
        if last_error.get("stage") == "check" and sql_text.strip() == (state.final_sql or "").strip():
            state.warnings.append(last_error.get("message", ""))
            state.sql_attempts[-1].error = None
            return "ANSWER"
        state.result = None if last_error.get("stage") != "check" else state.result
        return "VALIDATE"

    def step_answer(self, state: AgentState, idx: DatabaseIndex) -> str:
        r = state.result
        state.chart = suggest_chart(r["columns"], r["rows"])
        if self.config.summarize and r["row_count"] > 0:
            try:
                system, user = build_summary_prompt(state.standalone_question, state.final_sql, r["columns"],
                                                    r["rows"], r["row_count"], r["truncated"])
                resp = self._llm(state, lambda: self.llm.complete_json(system, user, SUMMARY_SCHEMA, 2048))
                state.summary = str(resp.data.get("summary") or "") or None
                state.explanation = str(resp.data.get("explanation") or "") or None
            except (LLMError, BudgetExceeded) as e:  # the answer stands without a summary
                log.warning("summary failed: %s", e)
        elif r["row_count"] == 0:
            state.summary = "The query ran successfully but returned no rows."
        state.status = "ok"
        state.emit("result", columns=r["columns"], rows=r["rows"], row_count=r["row_count"],
                   truncated=r["truncated"], sql=state.final_sql, chart=state.chart, summary=state.summary,
                   explanation=state.explanation, warnings=state.warnings)
        return END

    def step_give_up(self, state: AgentState, idx: DatabaseIndex) -> str:
        if state.status != "error":
            state.status = "gave_up"
        tried = [a.sql for a in state.sql_attempts if a.sql]
        state.emit("gave_up", message=f"I couldn't answer this reliably: {state.failure or 'unknown error'}",
                   attempts=len(tried), last_sql=tried[-1] if tried else None)
        return END


def _sql_from(resp) -> str:
    sql = str(resp.data.get("sql") or "").strip()
    if sql.startswith("```"):
        sql = sql.strip("`").strip()
        sql = sql[3:].strip() if sql.lower().startswith("sql") else sql
    return sql.rstrip(";").strip()
