"""Plain data classes describing a target database's schema."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

from app.sql.identifiers import qualified


@dataclass
class Column:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    description: str = ""
    samples: list[str] = field(default_factory=list)


@dataclass
class ForeignKey:
    table: str
    column: str
    ref_table: str
    ref_column: str
    inferred: bool = False  # True when guessed from naming, not declared in the DB

    @property
    def condition(self) -> str:
        return self.sql("sqlite")

    def sql(self, dialect: str) -> str:
        """The join condition, with names quoted as the dialect requires."""
        return f"{qualified(self.table, self.column, dialect)} = {qualified(self.ref_table, self.ref_column, dialect)}"


@dataclass
class Table:
    name: str
    columns: list[Column]
    description: str = ""
    row_count: int | None = None
    sample_rows: list[list] = field(default_factory=list)

    def column(self, name: str) -> Column | None:
        lname = name.lower()
        for c in self.columns:
            if c.name.lower() == lname:
                return c
        return None


@dataclass
class Schema:
    db_id: str
    dialect: str  # "sqlite" | "postgres"
    tables: list[Table]
    foreign_keys: list[ForeignKey] = field(default_factory=list)

    def table(self, name: str) -> Table | None:
        lname = name.lower()
        for t in self.tables:
            if t.name.lower() == lname:
                return t
        return None

    @property
    def table_names(self) -> list[str]:
        return [t.name for t in self.tables]

    def structure_hash(self) -> str:
        """Hash of names, types, keys and descriptions: re-index when any of them changes
        (including descriptions added in databases.yaml). Data rows are not included."""
        payload = {
            "tables": sorted(
                (t.name, t.description, sorted((c.name, c.type, c.primary_key, c.description) for c in t.columns))
                for t in self.tables
            ),
            "fks": sorted((f.table, f.column, f.ref_table, f.ref_column) for f in self.foreign_keys),
        }
        return hashlib.sha256(json.dumps(payload, default=str).encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Schema:
        tables = [
            Table(
                name=t["name"],
                columns=[Column(**c) for c in t["columns"]],
                description=t.get("description", ""),
                row_count=t.get("row_count"),
                sample_rows=t.get("sample_rows", []),
            )
            for t in d["tables"]
        ]
        fks = [ForeignKey(**f) for f in d.get("foreign_keys", [])]
        return cls(db_id=d["db_id"], dialect=d["dialect"], tables=tables, foreign_keys=fks)
