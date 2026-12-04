"""Result checker: catch queries that ran fine but are probably wrong."""

from __future__ import annotations

import re

from sqlglot import exp, parse_one

WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "twenty": 20}


def expected_top_n(question: str) -> int | None:
    q = question.lower()
    m = re.search(r"\b(?:top|first|best|worst|bottom|largest|smallest|highest|lowest)\s+(\d+|"
                  + "|".join(WORD_NUMBERS) + r")\b", q)
    if not m:
        m = re.search(r"\b(\d+|" + "|".join(WORD_NUMBERS) + r")\s+(?:most|least|best|worst|biggest|top)\b", q)
    if not m and re.search(r"\b(most|least|highest|lowest|best|worst|largest|smallest|biggest)\b", q):
        # "which 5 products had the most returns", "list the 3 customers who spent the most"
        m = re.search(r"\b(?:which|what|the|list|show|give me|find)\s+(\d+|" + "|".join(WORD_NUMBERS) + r")\s+[a-z]", q)
    if not m:
        return None
    tok = m.group(1)
    return int(tok) if tok.isdigit() else WORD_NUMBERS[tok]


def expects_single_value(question: str) -> bool:
    q = question.lower().strip()
    return bool(re.match(r"^(how many|what is the (total|average|number|count|sum)|what was the (total|average))", q))


def check_result(question: str, sql: str, dialect: str, columns: list[str], rows: list[list],
                 row_count: int, truncated: bool) -> list[str]:
    """Return human-readable notes; empty list = looks fine."""
    notes: list[str] = []
    try:
        tree = parse_one(sql, read=dialect)
    except Exception:  # noqa: BLE001
        tree = None
    has_join = bool(tree and list(tree.find_all(exp.Join)))
    has_agg = bool(tree and (list(tree.find_all(exp.AggFunc)) or tree.args.get("group")))
    has_distinct = bool(tree and tree.args.get("distinct"))

    if row_count == 0:
        notes.append(
            "The query returned no rows. Check filter values (exact spelling/case of literals, date "
            "formats and ranges) and join conditions."
        )
        return notes

    n = expected_top_n(question)
    if n is not None and row_count > n * 3 and row_count > n + 10:
        notes.append(f"The question asks for about {n} results but the query returned {row_count}"
                     f"{'+' if truncated else ''} rows. Add ORDER BY … LIMIT {n} or aggregate.")
    if expects_single_value(question) and row_count > 1 and len(columns) == 1 and not has_agg:
        notes.append(f"The question expects a single number but the query returned {row_count} rows.")

    if rows and len(rows) >= 1:
        null_cols = [c for i, c in enumerate(columns) if all(r[i] is None for r in rows)]
        if null_cols and len(null_cols) == len(columns):
            notes.append("Every value in the result is NULL. Check the columns and joins used.")
        elif null_cols and row_count > 1:
            notes.append(f"Column(s) {', '.join(null_cols)} are NULL in every row; a join or column may be wrong.")

    if has_join and not has_agg and not has_distinct and len(rows) >= 4:
        distinct = {tuple(map(str, r)) for r in rows}
        dup_ratio = 1 - len(distinct) / len(rows)
        if dup_ratio > 0.5:
            notes.append(f"{dup_ratio:.0%} of the rows are exact duplicates; a join probably multiplied rows. "
                         "Consider DISTINCT, aggregation, or a different join.")
    return notes
