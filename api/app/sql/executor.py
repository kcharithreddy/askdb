"""Run guarded SQL against a target database, read-only, with a timeout and a row cap."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import queue
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field

from app.schema.connection import TargetConfig, open_postgres_readonly, open_sqlite_readonly


@dataclass
class ExecResult:
    columns: list[str]
    rows: list[list]
    row_count: int
    truncated: bool
    duration_ms: float

    def as_dict(self) -> dict:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "duration_ms": round(self.duration_ms, 1),
        }


@dataclass
class ExecError(Exception):
    type: str  # syntax | unknown_name | timeout | too_expensive | permission | runtime | connection
    message: str
    position: int | None = None
    duration_ms: float = 0.0
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"type": self.type, "message": self.message, "position": self.position}


def to_jsonable(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() and abs(v) < 2**53 else float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(v))} bytes>"
    try:
        json.dumps(v)
        return v
    except TypeError:
        return str(v)


def _classify_sqlite(msg: str) -> str:
    m = msg.lower()
    if "syntax error" in m or "incomplete input" in m:
        return "syntax"
    if "no such column" in m or "no such table" in m or "ambiguous" in m:
        return "unknown_name"
    if "interrupted" in m:
        return "timeout"
    if "readonly" in m or "read-only" in m or "attempt to write" in m:
        return "permission"
    return "runtime"


class Executor:
    """Executes one query per call on a fresh read-only connection (SQLite) or a small
    pool of read-only connections (PostgreSQL)."""

    def __init__(self, cfg: TargetConfig, timeout_ms: int = 5000, max_rows: int = 1000,
                 max_explain_cost: float | None = None, pool_size: int = 4):
        self.cfg = cfg
        self.timeout_ms = timeout_ms
        self.max_rows = max_rows
        self.max_explain_cost = max_explain_cost
        self._pool: queue.Queue = queue.Queue(maxsize=pool_size)
        self._lock = threading.Lock()

    # --------------------------------------------------------------- api
    def run(self, sql: str, max_rows: int | None = None) -> ExecResult:
        max_rows = max_rows or self.max_rows
        if self.cfg.dialect == "sqlite":
            return self._run_sqlite(sql, max_rows)
        return self._run_postgres(sql, max_rows)

    # ------------------------------------------------------------ sqlite
    def _run_sqlite(self, sql: str, max_rows: int) -> ExecResult:
        t0 = time.perf_counter()
        deadline = t0 + self.timeout_ms / 1000
        try:
            conn = open_sqlite_readonly(self.cfg.sqlite_path)
        except Exception as e:  # noqa: BLE001
            raise ExecError("connection", str(e)) from e
        conn.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 10_000)
        try:
            cur = conn.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            rows = rows[:max_rows]
            out = [[to_jsonable(v) for v in r] for r in rows]
            return ExecResult(cols, out, len(out), truncated, (time.perf_counter() - t0) * 1000)
        except sqlite3.Error as e:
            msg = str(e)
            kind = _classify_sqlite(msg)
            if kind == "timeout":
                msg = f"Query exceeded the {self.timeout_ms} ms time limit and was cancelled."
            raise ExecError(kind, msg, duration_ms=(time.perf_counter() - t0) * 1000) from e
        finally:
            conn.close()

    # ---------------------------------------------------------- postgres
    def _get_pg(self):
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            try:
                return open_postgres_readonly(self.cfg.postgres_url(), self.timeout_ms)
            except Exception as e:  # noqa: BLE001
                raise ExecError("connection", f"could not connect to target database: {e}") from e

    def _put_pg(self, conn) -> None:
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            conn.close()

    def explain_cost(self, conn, sql: str) -> float | None:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN (FORMAT JSON) " + sql)
            plan = cur.fetchone()[0]
        if isinstance(plan, str):
            plan = json.loads(plan)
        return float(plan[0]["Plan"]["Total Cost"])

    def _run_postgres(self, sql: str, max_rows: int) -> ExecResult:
        import psycopg

        t0 = time.perf_counter()
        conn = self._get_pg()
        healthy = True
        try:
            if self.max_explain_cost:
                cost = self.explain_cost(conn, sql)
                if cost is not None and cost > self.max_explain_cost:
                    raise ExecError(
                        "too_expensive",
                        f"The query plan is too expensive (estimated cost {cost:,.0f} > "
                        f"{self.max_explain_cost:,.0f}). Add filters or aggregate before joining.",
                    )
            with conn.cursor() as cur:
                cur.execute(sql)
                cols = [d.name for d in cur.description or []]
                rows = cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            rows = rows[:max_rows]
            out = [[to_jsonable(v) for v in r] for r in rows]
            return ExecResult(cols, out, len(out), truncated, (time.perf_counter() - t0) * 1000)
        except psycopg.errors.QueryCanceled as e:
            raise ExecError("timeout", f"Query exceeded the {self.timeout_ms} ms time limit and was cancelled.",
                            duration_ms=(time.perf_counter() - t0) * 1000) from e
        except psycopg.errors.InsufficientPrivilege as e:
            raise ExecError("permission", str(e).splitlines()[0]) from e
        except psycopg.errors.ReadOnlySqlTransaction as e:
            raise ExecError("permission", str(e).splitlines()[0]) from e
        except psycopg.errors.SyntaxError as e:
            raise ExecError("syntax", str(e).splitlines()[0], _pg_position(e)) from e
        except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable,
                psycopg.errors.UndefinedFunction, psycopg.errors.AmbiguousColumn) as e:
            raise ExecError("unknown_name", _pg_message(e), _pg_position(e)) from e
        except psycopg.Error as e:
            if isinstance(e, psycopg.OperationalError):
                healthy = False
            raise ExecError("runtime", _pg_message(e), _pg_position(e),
                            duration_ms=(time.perf_counter() - t0) * 1000) from e
        finally:
            try:
                conn.rollback()  # read-only anyway; end the transaction
            except Exception:  # noqa: BLE001
                healthy = False
            if healthy and not conn.closed:
                self._put_pg(conn)
            else:
                conn.close()


def _pg_message(e) -> str:
    diag = getattr(e, "diag", None)
    primary = (diag.message_primary if diag else None) or str(e).splitlines()[0]
    hint = diag.message_hint if diag else None
    return f"{primary} (hint: {hint})" if hint else primary


def _pg_position(e) -> int | None:
    diag = getattr(e, "diag", None)
    pos = diag.statement_position if diag else None
    if pos and re.fullmatch(r"\d+", str(pos)):
        return int(pos)
    return None
