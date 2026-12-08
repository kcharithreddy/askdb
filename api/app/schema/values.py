"""Value index + value linker.

Many wrong answers come from using a literal the data does not contain
(``'returned'`` instead of ``'RETURNED'``, ``'USA'`` instead of ``'United States'``).
At index time we store the distinct values of short text columns; at question time
we fuzzy-match phrases from the question against them, and resolve relative dates
("last month") against an explicit ``today`` that the caller passes in.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

from rapidfuzz import fuzz, process

from app.schema.connection import TargetConfig, open_postgres_readonly, open_sqlite_readonly
from app.schema.models import Schema
from app.sql.identifiers import qualified

TEXT_TYPES = ("CHAR", "TEXT", "CLOB", "STRING", "VARCHAR", "CHARACTER")
MAX_DISTINCT = 2000  # skip columns with more distinct values than this (free text, ids)
MAX_VALUE_LEN = 60

STOPWORDS = set(
    """a an the of in on for to by with and or is are was were be been what which who whom how many much
    show list give me find all each per top most least than more less from at as that this these those
    there their its it do does did has have had number count total average avg sum name names get between
    over under before after during since until into about any some not no only also please tell whose when
    where why order orders by last first year month week day days""".split()
)


@dataclass
class ValueEntry:
    table: str
    column: str
    value: str


@dataclass
class ValueMatch:
    phrase: str
    table: str
    column: str
    value: str
    score: float

    @property
    def hint(self) -> str:
        return self.sql_hint("sqlite")

    def sql_hint(self, dialect: str) -> str:
        v = self.value.replace("'", "''")
        return f"{qualified(self.table, self.column, dialect)} = '{v}'"


@dataclass
class DateRange:
    phrase: str
    start: date  # inclusive
    end: date  # exclusive

    @property
    def hint(self) -> str:
        return f'"{self.phrase}" means >= \'{self.start.isoformat()}\' AND < \'{self.end.isoformat()}\''


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_value_index(cfg: TargetConfig, schema: Schema, statement_timeout_ms: int = 15000) -> list[ValueEntry]:
    """Collect distinct values of low-cardinality text columns."""
    targets = [
        (t.name, c.name)
        for t in schema.tables
        for c in t.columns
        if any(k in c.type.upper() for k in TEXT_TYPES) and not c.primary_key
    ]
    entries: list[ValueEntry] = []
    if cfg.dialect == "sqlite":
        conn = open_sqlite_readonly(cfg.sqlite_path)

        def run(sql):
            return conn.execute(sql).fetchall()
    else:
        conn = open_postgres_readonly(cfg.postgres_url(), statement_timeout_ms)

        def run(sql):
            with conn.cursor() as cur:
                cur.execute(sql)
                out = cur.fetchall()
            conn.commit()
            return out

    try:
        for tname, cname in targets:
            try:
                rows = run(
                    f"SELECT DISTINCT {_q(cname)} FROM {_q(tname)} WHERE {_q(cname)} IS NOT NULL "
                    f"LIMIT {MAX_DISTINCT + 1}"
                )
            except Exception:  # noqa: BLE001
                if cfg.dialect == "postgres":
                    conn.rollback()
                continue
            if len(rows) > MAX_DISTINCT:
                continue
            for (v,) in rows:
                if isinstance(v, str) and 0 < len(v) <= MAX_VALUE_LEN:
                    entries.append(ValueEntry(tname, cname, v))
    finally:
        conn.close()
    return entries


class ValueLinker:
    def __init__(self, entries: list[ValueEntry]):
        self.entries = entries
        self._choices = [e.value.lower() for e in entries]

    # ---------------------------------------------------------------- phrases
    @staticmethod
    def candidate_phrases(question: str) -> list[str]:
        phrases: list[str] = []
        phrases += re.findall(r"['\"“‘]([^'\"”’]{1,60})['\"”’]", question)  # quoted text
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9&.\-']*", question)
        n = len(tokens)
        for size in (3, 2, 1):
            for i in range(n - size + 1):
                gram = tokens[i : i + size]
                if gram[0].lower() in STOPWORDS or gram[-1].lower() in STOPWORDS:
                    continue
                if size == 1 and (len(gram[0]) < 3 or gram[0].isdigit()):
                    continue
                phrases.append(" ".join(gram))
        return list(dict.fromkeys(p.strip() for p in phrases if p.strip()))

    def link(self, question: str, allowed_tables: set[str] | None = None, threshold: float = 88.0,
             limit: int = 8) -> list[ValueMatch]:
        if not self.entries:
            return []
        matches: dict[tuple[str, str, str], ValueMatch] = {}
        for phrase in self.candidate_phrases(question):
            p = phrase.lower()
            hits = process.extract(p, self._choices, scorer=fuzz.ratio, limit=5, score_cutoff=threshold)
            for _choice, score, idx in hits:
                e = self.entries[idx]
                if allowed_tables is not None and e.table not in allowed_tables:
                    continue
                key = (e.table, e.column, e.value)
                # an exact (case-insensitive) hit beats fuzzy hits; longer phrases beat shorter
                s = float(score) + (5.0 if e.value.lower() == p else 0.0) + min(len(p), 20) / 20
                if key not in matches or matches[key].score < s:
                    matches[key] = ValueMatch(phrase, e.table, e.column, e.value, s)
        ranked = sorted(matches.values(), key=lambda m: -m.score)
        # keep one value per phrase+column, then cap
        seen, out = set(), []
        for m in ranked:
            k = (m.phrase.lower(), m.table, m.column)
            if k in seen:
                continue
            seen.add(k)
            out.append(m)
        return out[:limit]

    def tables_for(self, question: str) -> list[str]:
        return list(dict.fromkeys(m.table for m in self.link(question)))


# ---------------------------------------------------------------------- dates
def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def resolve_dates(question: str, today: date) -> list[DateRange]:
    q = question.lower()
    out: list[DateRange] = []

    def add(phrase, start, end):
        out.append(DateRange(phrase, start, end))

    if "yesterday" in q:
        add("yesterday", today - timedelta(days=1), today)
    if "today" in q:
        add("today", today, today + timedelta(days=1))
    if "this month" in q:
        add("this month", _month_start(today), _add_months(_month_start(today), 1))
    if "last month" in q or "previous month" in q:
        start = _add_months(_month_start(today), -1)
        add("last month", start, _month_start(today))
    if "this year" in q:
        add("this year", date(today.year, 1, 1), date(today.year + 1, 1, 1))
    if "last year" in q or "previous year" in q:
        add("last year", date(today.year - 1, 1, 1), date(today.year, 1, 1))
    if "this week" in q:
        start = today - timedelta(days=today.weekday())
        add("this week", start, start + timedelta(days=7))
    if "last week" in q:
        start = today - timedelta(days=today.weekday() + 7)
        add("last week", start, start + timedelta(days=7))
    qstart = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    if "this quarter" in q:
        add("this quarter", qstart, _add_months(qstart, 3))
    if "last quarter" in q:
        add("last quarter", _add_months(qstart, -3), qstart)
    for m in re.finditer(r"(?:last|past|previous)\s+(\d{1,3})\s+(day|week|month|year)s?", q):
        n, unit = int(m.group(1)), m.group(2)
        if unit == "day":
            start = today - timedelta(days=n)
        elif unit == "week":
            start = today - timedelta(weeks=n)
        elif unit == "month":
            start = _add_months(today, -n)
        else:
            start = _add_months(today, -12 * n)
        add(m.group(0), start, today + timedelta(days=1))
    for m in re.finditer(r"\b(?:in|during)\s+((?:19|20)\d{2})\b", q):
        y = int(m.group(1))
        add(m.group(0), date(y, 1, 1), date(y + 1, 1, 1))
    months = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
    for m in re.finditer(r"\b(" + "|".join(months) + r")\s+((?:19|20)\d{2})\b", q):
        mi, y = months[m.group(1)], int(m.group(2))
        start = date(y, mi, 1)
        add(m.group(0), start, _add_months(start, 1))
    return out
