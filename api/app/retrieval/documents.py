"""Turn tables into searchable text documents, and tokenize text for BM25."""

from __future__ import annotations

import re

from app.schema.models import Schema, Table

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def split_identifier(name: str) -> list[str]:
    """``orderDate`` / ``order_date`` / ``OrderDate`` -> ["order", "date"]."""
    parts = re.split(r"[_\W]+", _CAMEL.sub(" ", name))
    return [p.lower() for p in parts if p]


def _stem(tok: str) -> str:
    # Tiny plural stemmer: "returns"->"return", "categories"->"category", "boxes"->"box",
    # "warehouses"->"warehouse". Words like "status"/"analysis" are kept.
    if len(tok) <= 3:
        return tok
    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if tok.endswith(("sses", "xes", "zes", "ches", "shes")):
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    toks: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+", text):
        for t in split_identifier(raw) or [raw.lower()]:
            toks.append(_stem(t))
    return toks


def table_document(t: Table) -> str:
    """Name + description + every column (name, type, description, a few sample values)."""
    lines = [f"table {t.name} ({' '.join(split_identifier(t.name))})"]
    if t.description:
        lines.append(t.description)
    for c in t.columns:
        bits = [c.name, " ".join(split_identifier(c.name)), c.type.lower()]
        if c.description:
            bits.append(c.description)
        if c.samples:
            bits.append("e.g. " + ", ".join(c.samples[:3]))
        lines.append(" ".join(bits))
    return "\n".join(lines)


def schema_documents(schema: Schema) -> list[tuple[str, str]]:
    return [(t.name, table_document(t)) for t in schema.tables]
