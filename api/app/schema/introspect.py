"""Read a target database's structure: tables, columns, keys, comments and samples."""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.schema.connection import TargetConfig, open_postgres_readonly, open_sqlite_readonly
from app.schema.models import Column, ForeignKey, Schema, Table

SAMPLE_ROWS = 3
SAMPLE_VALUES = 5


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _short(v, limit: int = 60):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "<binary>"
    if isinstance(v, str) and len(v) > limit:
        return v[:limit] + "…"
    return v


def introspect(cfg: TargetConfig, statement_timeout_ms: int = 15000) -> Schema:
    if cfg.dialect == "sqlite":
        schema = _introspect_sqlite(cfg)
    elif cfg.dialect == "postgres":
        schema = _introspect_postgres(cfg, statement_timeout_ms)
    else:
        raise ValueError(f"unsupported dialect {cfg.dialect}")
    apply_descriptions(schema, cfg.descriptions)
    schema.foreign_keys.extend(infer_foreign_keys(schema))
    return schema


def apply_descriptions(schema: Schema, descriptions: dict[str, str]) -> None:
    for key, text in (descriptions or {}).items():
        if "." in key:
            tname, cname = key.split(".", 1)
            t = schema.table(tname)
            c = t.column(cname) if t else None
            if c and text:
                c.description = text
        else:
            t = schema.table(key)
            if t and text:
                t.description = text


# --------------------------------------------------------------------------- sqlite
def _introspect_sqlite(cfg: TargetConfig) -> Schema:
    conn = open_sqlite_readonly(cfg.sqlite_path)
    try:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        tables: list[Table] = []
        fks: list[ForeignKey] = []
        for name in names:
            if not cfg.is_table_allowed(name):
                continue
            cols = []
            for _cid, cname, ctype, notnull, _default, pk in conn.execute(f"PRAGMA table_info({_q(name)})"):
                if cfg.is_blocked(name, cname):
                    continue
                cols.append(Column(cname, (ctype or "TEXT").upper(), nullable=not notnull, primary_key=bool(pk)))
            for row in conn.execute(f"PRAGMA foreign_key_list({_q(name)})"):
                ref_table, from_col, to_col = row[2], row[3], row[4]
                if to_col is None:  # FK to the referenced table's primary key
                    pk_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({_q(ref_table)})") if r[5]]
                    to_col = pk_cols[0] if pk_cols else "rowid"
                fks.append(ForeignKey(name, from_col, ref_table, to_col))
            t = Table(name=name, columns=cols)
            t.row_count = conn.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]
            _fill_samples(t, lambda sql: conn.execute(sql).fetchall())
            tables.append(t)
        # drop FKs that point at tables/columns we filtered out
        kept = {t.name.lower() for t in tables}
        fks = [f for f in fks if f.table.lower() in kept and f.ref_table.lower() in kept]
        return Schema(db_id=cfg.id, dialect="sqlite", tables=tables, foreign_keys=_canonical_fks(fks, tables))
    finally:
        conn.close()


# ------------------------------------------------------------------------- postgres
def _introspect_postgres(cfg: TargetConfig, statement_timeout_ms: int) -> Schema:
    conn = open_postgres_readonly(cfg.postgres_url(), statement_timeout_ms)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.table_schema, c.table_name, c.column_name, c.data_type, c.is_nullable,
                       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position),
                       obj_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, 'pg_class')
                FROM information_schema.columns c
                JOIN information_schema.tables t
                  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
                WHERE c.table_schema = ANY(%s) AND t.table_type = 'BASE TABLE'
                ORDER BY c.table_schema, c.table_name, c.ordinal_position
                """,
                (cfg.schemas,),
            )
            rows = cur.fetchall()
            cur.execute(
                """
                SELECT kcu.table_name, kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
                WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = ANY(%s)
                """,
                (cfg.schemas,),
            )
            pks = {(t, c) for t, c in cur.fetchall()}
            cur.execute(
                """
                SELECT cl.relname, att.attname, rcl.relname, ratt.attname
                FROM pg_constraint con
                JOIN pg_class cl ON cl.oid = con.conrelid
                JOIN pg_namespace ns ON ns.oid = cl.relnamespace
                JOIN pg_class rcl ON rcl.oid = con.confrelid
                CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(col, rcol)
                JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.col
                JOIN pg_attribute ratt ON ratt.attrelid = con.confrelid AND ratt.attnum = k.rcol
                WHERE con.contype = 'f' AND ns.nspname = ANY(%s)
                """,
                (cfg.schemas,),
            )
            fk_rows = cur.fetchall()
            cur.execute(
                """SELECT c.relname, c.reltuples::bigint FROM pg_class c
                   JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = ANY(%s) AND c.relkind = 'r'""",
                (cfg.schemas,),
            )
            estimates = dict(cur.fetchall())
        conn.commit()

        by_table: dict[str, Table] = {}
        for _schema, tname, cname, ctype, nullable, ccomment, tcomment in rows:
            if not cfg.is_table_allowed(tname):
                continue
            t = by_table.setdefault(tname, Table(name=tname, columns=[], description=tcomment or ""))
            if cfg.is_blocked(tname, cname):
                continue
            t.columns.append(
                Column(cname, ctype.upper(), nullable == "YES", (tname, cname) in pks, description=ccomment or "")
            )

        def run(sql: str):
            with conn.cursor() as cur:
                cur.execute(sql)
                out = cur.fetchall()
            conn.commit()
            return out

        for t in by_table.values():
            est = estimates.get(t.name)
            t.row_count = int(est) if est is not None and est >= 0 else None
            _fill_samples(t, run)
        fks = [
            ForeignKey(a, b, c, d)
            for a, b, c, d in fk_rows
            if a in by_table and c in by_table and not cfg.is_blocked(a, b)
        ]
        tables = sorted(by_table.values(), key=lambda t: t.name)
        return Schema(db_id=cfg.id, dialect="postgres", tables=tables, foreign_keys=_canonical_fks(fks, tables))
    finally:
        conn.close()


# --------------------------------------------------------------------------- shared
def _fill_samples(t: Table, run) -> None:
    if not t.columns:
        return
    col_list = ", ".join(_q(c.name) for c in t.columns)
    try:
        rows = run(f"SELECT {col_list} FROM {_q(t.name)} LIMIT {SAMPLE_ROWS}")
        t.sample_rows = [[_short(v) for v in r] for r in rows]
    except Exception:  # noqa: BLE001 - samples are best effort
        t.sample_rows = []
    for c in t.columns:
        try:
            vals = run(
                f"SELECT DISTINCT {_q(c.name)} FROM {_q(t.name)} WHERE {_q(c.name)} IS NOT NULL LIMIT {SAMPLE_VALUES}"
            )
            c.samples = [str(_short(v[0], 40)) for v in vals]
        except Exception:  # noqa: BLE001
            c.samples = []


def _canonical_fks(fks: Iterable[ForeignKey], tables: list[Table]) -> list[ForeignKey]:
    """Fix the case of table/column names and drop duplicates."""
    lookup = {t.name.lower(): t for t in tables}
    seen, out = set(), []
    for f in fks:
        t, r = lookup.get(f.table.lower()), lookup.get(f.ref_table.lower())
        if not t or not r:
            continue
        c, rc = t.column(f.column), r.column(f.ref_column)
        if not c or not rc:
            continue
        key = (t.name, c.name, r.name, rc.name)
        if key in seen:
            continue
        seen.add(key)
        out.append(ForeignKey(*key, inferred=f.inferred))
    return out


def _singular_variants(prefix: str) -> list[str]:
    v = [prefix, prefix + "s", prefix + "es"]
    if prefix.endswith("y"):
        v.append(prefix[:-1] + "ies")
    return v


def infer_foreign_keys(schema: Schema) -> list[ForeignKey]:
    """Guess join edges the DB does not declare (common in Spider/BIRD and legacy DBs).

    Rules: ``<x>_id`` -> table named x / xs / xes / (x-y)ies on its primary key; and a
    column whose name equals another table's single-column primary key.
    """
    existing = {(f.table.lower(), f.column.lower()) for f in schema.foreign_keys}
    pk_of: dict[str, str] = {}
    for t in schema.tables:
        pks = [c.name for c in t.columns if c.primary_key]
        if len(pks) == 1:
            pk_of[t.name.lower()] = pks[0]
    out: list[ForeignKey] = []
    for t in schema.tables:
        for c in t.columns:
            if (t.name.lower(), c.name.lower()) in existing:
                continue
            if c.primary_key and len([x for x in t.columns if x.primary_key]) == 1:
                continue
            m = re.fullmatch(r"(.+?)_?id", c.name, flags=re.IGNORECASE)
            target = None
            if m:
                for cand in _singular_variants(m.group(1).lower().rstrip("_")):
                    if cand in pk_of and cand != t.name.lower():
                        target = (cand, pk_of[cand])
                        break
            if not target:
                for tname, pk in pk_of.items():
                    if tname != t.name.lower() and pk.lower() == c.name.lower() and pk.lower() != "id":
                        target = (tname, pk)
                        break
            if target:
                ref = schema.table(target[0])
                out.append(ForeignKey(t.name, c.name, ref.name, target[1], inferred=True))
                existing.add((t.name.lower(), c.name.lower()))
    return out
