"""Rule-based chart suggestion. Returns a small spec the UI renders with Recharts.

- one numeric value                 -> "stat"
- a time column + numeric column(s) -> "line"
- a category column + numeric(s)    -> "bar" (<= 50 rows)
- otherwise                         -> None (table only)
"""

from __future__ import annotations

import re

_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?)?)?")
_TIME_NAME = re.compile(r"(date|day|week|month|year|quarter|period|time|_at$|^ts$)", re.I)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def column_kinds(columns: list[str], rows: list[list]) -> dict[str, str]:
    kinds = {}
    for i, c in enumerate(columns):
        vals = [r[i] for r in rows if r[i] is not None]
        if not vals:
            kinds[c] = "empty"
        elif all(_is_number(v) for v in vals):
            # a numeric year/month column (e.g. 2024, or month 1..12) named like time is temporal
            if _TIME_NAME.search(c) and all(isinstance(v, int) for v in vals):
                kinds[c] = "temporal"
            elif re.search(r"(^id$|_id$)", c, re.I):
                kinds[c] = "category"
            else:
                kinds[c] = "number"
        elif all(isinstance(v, str) and _DATE.match(v) and len(v) >= 4 for v in vals) and (
            _TIME_NAME.search(c) or all(len(v) >= 7 and v[4] == "-" for v in vals)
        ):
            kinds[c] = "temporal"
        else:
            kinds[c] = "category"
    return kinds


def suggest_chart(columns: list[str], rows: list[list]) -> dict | None:
    if not rows or not columns:
        return None
    kinds = column_kinds(columns, rows)
    numbers = [c for c in columns if kinds[c] == "number"]
    temporal = [c for c in columns if kinds[c] == "temporal"]
    cats = [c for c in columns if kinds[c] == "category"]

    if len(rows) == 1 and len(columns) == 1 and numbers:
        return {"type": "stat", "value": rows[0][0], "label": columns[0]}
    if len(rows) == 1 and len(numbers) == 1 and len(columns) <= 2:
        label = next((c for c in columns if c != numbers[0]), numbers[0])
        idx = columns.index(numbers[0])
        return {"type": "stat", "value": rows[0][idx], "label": numbers[0] if label == numbers[0] else
                f"{numbers[0]} ({rows[0][columns.index(label)]})"}
    if temporal and numbers and len(rows) >= 2:
        x = temporal[0]
        series = cats[0] if cats and len(numbers) == 1 else None
        return {"type": "line", "x": x, "y": numbers[:3], "series": series}
    if cats and numbers and len(rows) <= 50:
        return {"type": "bar", "x": cats[0], "y": numbers[:3]}
    return None
