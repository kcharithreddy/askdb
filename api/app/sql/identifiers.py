"""When a table or column name must be written in double quotes.

PostgreSQL folds unquoted names to lower case, so a table created as "College" (as ORMs such as
Prisma do) is only reachable as "College", never as College or college. SQLite compares names
case-insensitively, so there only odd characters and reserved words need quotes.
"""

from __future__ import annotations

import re

# Words PostgreSQL reserves (cannot be used as a bare table or column name), plus a few that
# SQLite also rejects. Lower case.
RESERVED = frozenset("""
all analyse analyze and any array as asc asymmetric authorization binary both case cast check collate collation
column concurrently constraint create cross current_catalog current_date current_role current_schema current_time
current_timestamp current_user default deferrable desc distinct do else end except false fetch for foreign freeze
from full grant group having ilike in initially inner intersect into is isnull join lateral leading left like limit
localtime localtimestamp natural not notnull null offset on only or order outer overlaps placing primary references
returning right select session_user similar some symmetric system_user table tablesample then to trailing true union
unique user using variadic verbose when where window with
""".split())

_PG_PLAIN = re.compile(r"[a-z_][a-z0-9_$]*")
_SQLITE_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def needs_quotes(name: str, dialect: str = "sqlite") -> bool:
    plain = _PG_PLAIN if dialect in ("postgres", "postgresql") else _SQLITE_PLAIN
    return not plain.fullmatch(name) or name.lower() in RESERVED


def ident(name: str, dialect: str = "sqlite") -> str:
    """The name as it must be written in SQL for this dialect."""
    return '"' + name.replace('"', '""') + '"' if needs_quotes(name, dialect) else name


def qualified(table: str, column: str, dialect: str = "sqlite") -> str:
    return f"{ident(table, dialect)}.{ident(column, dialect)}"
