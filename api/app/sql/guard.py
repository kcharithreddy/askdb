"""SQL guard: never trust the LLM.

Checks, on the sqlglot syntax tree:
1. exactly one statement, and it is a read-only query (SELECT / WITH … SELECT / set operations);
   no DML/DDL, no SELECT … INTO, no row locks, no dangerous functions;
2. every table and column exists in the (filtered) schema — unknown names come back with
   the closest real names so the repair step can fix them;
3. a LIMIT is present and not larger than ``max_rows``.

The guard is one of several layers: target DB connections are also read-only (SELECT-only
role, READ ONLY transactions, statement timeout).
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.schema.models import Schema
from app.sql.identifiers import needs_quotes

DIALECTS = {"postgres": "postgres", "postgresql": "postgres", "sqlite": "sqlite"}

FORBIDDEN_NODE_NAMES = [
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterTable", "TruncateTable",
    "Command", "Into", "Lock", "Set", "Pragma", "Transaction", "Commit", "Rollback", "Grant", "Revoke",
    "Copy", "Use", "Attach", "Detach", "Analyze", "Kill", "Execute", "Call", "LoadData", "Refresh", "Cache",
    "Uncache", "Comment", "Describe", "Show",
]
FORBIDDEN_NODES = tuple(getattr(exp, n) for n in FORBIDDEN_NODE_NAMES if hasattr(exp, n))

FORBIDDEN_FUNCTIONS = {
    # postgres
    "pg_sleep", "pg_sleep_for", "pg_sleep_until", "pg_read_file", "pg_read_binary_file", "pg_ls_dir",
    "pg_stat_file", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf", "pg_rotate_logfile",
    "lo_import", "lo_export", "lo_get", "lo_put", "lo_unlink", "dblink", "dblink_exec", "dblink_connect",
    "dblink_send_query", "set_config", "pg_advisory_lock", "pg_advisory_xact_lock", "query_to_xml",
    "pg_logical_emit_message", "txid_current", "nextval", "setval", "currval",
    # sqlite
    "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "sqlite_compileoption_get",
}


@dataclass
class GuardIssue:
    type: str  # parse_error | not_read_only | forbidden_function | unknown_table | unknown_column | ...
    message: str
    suggestions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"type": self.type, "message": self.message, "suggestions": self.suggestions}


@dataclass
class GuardResult:
    ok: bool
    sql: str
    issues: list[GuardIssue] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    limit_applied: bool = False

    @property
    def error_message(self) -> str:
        return "\n".join(i.message for i in self.issues)


def _close(name: str, options: list[str], n: int = 3) -> list[str]:
    lower = {o.lower(): o for o in options}
    return [lower[m] for m in difflib.get_close_matches(name.lower(), list(lower), n=n, cutoff=0.5)]


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).lower()
    return (node.sql_name() if hasattr(node, "sql_name") else node.key).lower()


class SQLGuard:
    def __init__(self, schema: Schema, dialect: str, max_rows: int = 1000, enforce_limit: bool = True):
        self.schema = schema
        self.dialect = DIALECTS.get(dialect, dialect)
        self.max_rows = max_rows
        self.enforce_limit = enforce_limit
        self._tables = {t.name.lower(): t for t in schema.tables}

    # ------------------------------------------------------------------ public
    def check(self, sql: str) -> GuardResult:
        sql = (sql or "").strip().rstrip(";").strip()
        if not sql:
            return GuardResult(False, sql, [GuardIssue("empty", "The SQL is empty.")])
        try:
            statements = [s for s in sqlglot.parse(sql, read=self.dialect) if s is not None]
        except ParseError as e:
            msg = str(e).splitlines()[0] if str(e) else "could not parse SQL"
            return GuardResult(False, sql, [GuardIssue("parse_error", f"Syntax error: {msg}")])
        if len(statements) != 1:
            return GuardResult(
                False, sql, [GuardIssue("multiple_statements", "Exactly one SQL statement is allowed.")]
            )
        tree = statements[0]

        issues = self._check_read_only(tree)
        if issues:
            return GuardResult(False, sql, issues)
        issues = self._check_names(tree)
        tables = sorted({t.name for t in tree.find_all(exp.Table) if t.name.lower() in self._tables})
        if issues:
            return GuardResult(False, sql, issues, tables)

        out_sql, limited = sql, False
        if self._fix_identifier_case(tree):
            out_sql = tree.sql(dialect=self.dialect)
        if self.enforce_limit:
            out_sql, limited = self._apply_limit(tree, out_sql)
        return GuardResult(True, out_sql, [], tables, limited)

    # ------------------------------------------------------- identifier case
    def _fix_identifier_case(self, tree: exp.Expression) -> bool:
        """On PostgreSQL, write names of real mixed-case or reserved tables and columns in their exact
        quoted form (College -> "College"), since unquoted names are folded to lower case. Names the
        query defines itself (aliases, CTEs) are left alone. Returns True if anything changed."""
        if self.dialect != "postgres":
            return False
        own = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        own |= {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
        own |= {t.alias.lower() for t in tree.find_all(exp.Table) if t.alias}
        own |= {q.alias.lower() for q in tree.find_all(exp.Subquery) if q.alias}
        columns: dict[str, str] = {}
        for t in self.schema.tables:
            for c in t.columns:
                columns.setdefault(c.name.lower(), c.name)
        changed = False

        def fix(node: exp.Identifier, exact: str) -> None:
            nonlocal changed
            if needs_quotes(exact, "postgres") and (node.this != exact or not node.quoted):
                node.set("this", exact)
                node.set("quoted", True)
                changed = True

        for t in tree.find_all(exp.Table):
            real = self._tables.get(t.name.lower())
            if real is not None and t.name.lower() not in own and isinstance(t.this, exp.Identifier):
                fix(t.this, real.name)
        for col in tree.find_all(exp.Column):
            name = col.this
            if isinstance(name, exp.Identifier) and (name.quoted or name.name.lower() not in own):
                exact = columns.get(name.name.lower())
                if exact is not None:
                    fix(name, exact)
            qual = col.args.get("table")
            if isinstance(qual, exp.Identifier) and qual.name.lower() not in own:
                real = self._tables.get(qual.name.lower())
                if real is not None:
                    fix(qual, real.name)
        return changed

    # ------------------------------------------------------------ read-only
    def _check_read_only(self, tree: exp.Expression) -> list[GuardIssue]:
        if not isinstance(tree, exp.Query):
            kind = tree.key.upper()
            return [GuardIssue("not_read_only", f"Only SELECT queries are allowed (got {kind}).")]
        for node in tree.walk():
            if isinstance(node, FORBIDDEN_NODES):
                return [GuardIssue("not_read_only", f"Forbidden clause or statement: {node.key.upper()}.")]
            if isinstance(node, exp.Func):
                name = _func_name(node)
                if name in FORBIDDEN_FUNCTIONS or name.startswith("pg_") and name not in ("pg_typeof",):
                    return [GuardIssue("forbidden_function", f"Function {name}() is not allowed.")]
        return []

    # ----------------------------------------------------------- names
    def _check_names(self, tree: exp.Expression) -> list[GuardIssue]:
        issues: list[GuardIssue] = []
        cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}

        for t in tree.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier):
                continue  # table-valued function, e.g. generate_series(...)
            name = t.name.lower()
            if name in cte_names or name in self._tables:
                continue
            sugg = _close(t.name, [x.name for x in self.schema.tables])
            hint = f" Did you mean: {', '.join(sugg)}?" if sugg else ""
            issues.append(GuardIssue("unknown_table", f"Table {t.name} does not exist.{hint}", sugg))
        if issues:
            return issues

        try:
            scopes = traverse_scope(tree)
        except Exception:  # noqa: BLE001 - scope analysis is best effort; the DB is the final judge
            return []
        seen: set[str] = set()
        for scope in scopes:
            for col in scope.columns:
                # sqlglot can list a subquery's columns in the outer scope too; check each column
                # only in the scope whose SELECT directly encloses it.
                if isinstance(scope.expression, exp.Select) and col.find_ancestor(exp.Select) is not scope.expression:
                    continue
                issue = self._check_column(scope, col)
                if issue and issue.message not in seen:
                    seen.add(issue.message)
                    issues.append(issue)
        return issues

    def _sources(self, scope: Scope) -> dict[str, object]:
        """alias -> exp.Table (real table) or Scope (CTE / derived table), incl. outer scopes."""
        chain, s = [], scope
        while s is not None:
            chain.append(s)
            s = s.parent
        merged: dict[str, object] = {}
        for s in reversed(chain):  # inner scopes shadow outer ones
            for alias, src in s.sources.items():
                merged[alias.lower()] = src
        return merged

    def _source_columns(self, src) -> list[str] | None:
        """Column names a source exposes; None = unknown (accept anything)."""
        if isinstance(src, exp.Table):
            t = self._tables.get(src.name.lower())
            return [c.name for c in t.columns] if t else None
        if isinstance(src, Scope):
            q = src.expression
            if isinstance(q, exp.Query):
                if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
                       for e in q.selects):
                    return None
                names = q.named_selects
                return names if names else None
        return None

    def _check_column(self, scope: Scope, col: exp.Column) -> GuardIssue | None:
        if isinstance(col.this, exp.Star):
            return None
        name = col.name
        if not name:
            return None
        sources = self._sources(scope)
        qualifier = col.table.lower() if col.table else ""
        if qualifier:
            src = sources.get(qualifier)
            if src is None:
                if qualifier in self._tables:  # schema-qualified style "table.col" without alias in FROM
                    src_cols = [c.name for c in self._tables[qualifier].columns]
                else:
                    sugg = _close(col.table, list(sources))
                    return GuardIssue(
                        "unknown_alias",
                        f"Table or alias {col.table} is not in the FROM clause (column {col.table}.{name}).",
                        sugg,
                    )
            else:
                src_cols = self._source_columns(src)
            if src_cols is None or name.lower() in {c.lower() for c in src_cols}:
                return None
            table_label = src.name if isinstance(src, exp.Table) else col.table
            sugg = _close(name, src_cols)
            hint = f" Did you mean: {', '.join(f'{col.table}.{s}' for s in sugg)}?" if sugg else ""
            return GuardIssue(
                "unknown_column",
                f"Column {col.table}.{name} does not exist.{hint} Columns of {table_label}: {', '.join(src_cols)}.",
                sugg,
            )

        # unqualified: must exist in some source, or be an output alias of this scope
        all_cols: list[str] = []
        for src in sources.values():
            cols = self._source_columns(src)
            if cols is None:
                return None
            all_cols.extend(cols)
        aliases = []
        if isinstance(scope.expression, exp.Select):
            aliases = [s.alias for s in scope.expression.selects if s.alias]
        if name.lower() in {c.lower() for c in all_cols + aliases}:
            return None
        if not sources:  # e.g. SELECT 1 AS x ORDER BY x, or a VALUES list
            return None
        sugg = _close(name, list(dict.fromkeys(all_cols)))
        hint = f" Did you mean: {', '.join(sugg)}?" if sugg else ""
        return GuardIssue("unknown_column", f"Column {name} does not exist in the tables used.{hint}", sugg)

    # ----------------------------------------------------------- limit
    def _apply_limit(self, tree: exp.Expression, original: str) -> tuple[str, bool]:
        limit = tree.args.get("limit")
        if limit is not None:
            expr = limit.expression if isinstance(limit, exp.Limit) else None
            if isinstance(expr, exp.Literal) and expr.is_int and int(expr.this) <= self.max_rows:
                return original, False
            if isinstance(expr, exp.Literal) and expr.is_int:
                limit.set("expression", exp.Literal.number(self.max_rows))
                return tree.sql(dialect=self.dialect), True
            return original, False  # non-literal limit; the executor still caps fetched rows
        if tree.args.get("fetch") is not None:
            return original, False
        new = tree.limit(self.max_rows, copy=True)
        return new.sql(dialect=self.dialect), True


def transpile(sql: str, source: str, target: str) -> str:
    """Convert SQL between dialects (e.g. a PostgreSQL query to SQLite)."""
    s, t = DIALECTS.get(source, source), DIALECTS.get(target, target)
    if s == t:
        return sql
    return sqlglot.transpile(sql, read=s, write=t)[0]
