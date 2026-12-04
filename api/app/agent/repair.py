"""Build the feedback the model gets when an attempt failed or looked wrong."""

from __future__ import annotations

import difflib
import re

from app.schema.models import Schema


def closest_columns(schema: Schema, tables: list[str], bad_name: str, n: int = 5) -> list[str]:
    options = []
    for tname in tables:
        t = schema.table(tname)
        if t:
            options += [f"{t.name}.{c.name}" for c in t.columns]
    short = {o.split(".", 1)[1].lower(): o for o in options}
    hits = difflib.get_close_matches(bad_name.lower(), list(short), n=n, cutoff=0.4)
    return [short[h] for h in hits]


def describe_problem(stage: str, error: dict, schema: Schema, tables: list[str]) -> str:
    msg = error.get("message", "")
    text = f"[{stage}] {msg}"
    if stage == "execute" and error.get("type") == "unknown_name":
        m = re.search(r'column "?([\w.]+)"? does not exist|no such column: ([\w.]+)', msg)
        if m:
            bad = (m.group(1) or m.group(2)).split(".")[-1]
            near = closest_columns(schema, tables, bad)
            if near:
                text += f"\nClosest real columns: {', '.join(near)}"
    return text
