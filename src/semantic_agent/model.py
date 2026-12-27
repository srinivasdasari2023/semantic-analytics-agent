"""The semantic model: what the tables mean, in a form that people can read and correct."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .text import plural


class Role(StrEnum):
    KEY = "key"
    FOREIGN_KEY = "foreign_key"
    DIMENSION = "dimension"
    TIME = "time"
    MEASURE = "measure"
    DETAIL = "detail"  # free text, contact details: can be listed, is never grouped by default


class Additivity(StrEnum):
    FULL = "additive"  # may be summed over everything
    SNAPSHOT = "snapshot"  # may be summed over items, never over time (stock, balances)
    NONE = "not_additive"  # may never be summed (prices, rates, temperatures)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Column(Strict):
    name: str
    source_name: str
    type: str  # integer, number, text, boolean, date, timestamp
    role: Role = Role.DETAIL
    distinct: int = 0
    nulls: int = 0
    first: date | None = None  # range of a time column
    last: date | None = None
    values: list[str] = Field(default_factory=list)  # examples, for short lists only
    synonyms: list[str] = Field(default_factory=list)


class Table(Strict):
    name: str
    source: str
    entity: str  # what one row is, in the singular
    rows: int
    key: list[str] = Field(default_factory=list)
    label_column: str | None = None
    label_unique: bool = True
    default_time: str | None = None  # "table.column"
    snapshot_date: str | None = None
    columns: list[Column] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    @property
    def entities(self) -> str:
        return plural(self.entity)


class Relationship(Strict):
    """Many rows of ``table`` point to one row of ``parent``."""

    table: str
    column: str
    parent: str
    parent_column: str
    coverage: float  # share of distinct values that exist in the parent
    confidence: float
    evidence: str
    active: bool = True  # suggestions are listed but not used until someone confirms them


class Factor(Strict):
    column: str  # "table.column", in the metric's table or a parent of it
    one_minus: float = 0  # 1 or 100 when the column is a discount: multiply by (1 - x / one_minus)


class Metric(Strict):
    name: str  # "table.something"
    label: str
    table: str
    agg: str = "sum"  # sum, avg, count, count_distinct, min, max, median, ratio, difference
    column: str | None = None
    factors: list[Factor] = Field(default_factory=list)  # row-level product, instead of a column
    parts: list[str] = Field(default_factory=list)  # two metric names for ratio and difference
    additivity: Additivity = Additivity.FULL
    unit: str = ""  # "money", "percent", "share", "" or a unit such as "kg"
    split_by: str | None = None  # column whose values must not be mixed, such as a currency
    confidence: float = 1.0
    reason: str = ""
    synonyms: list[str] = Field(default_factory=list)


class SemanticModel(Strict):
    tables: list[Table]
    relationships: list[Relationship] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # what was changed or assumed while reading
    primary_metric: str | None = None

    def table(self, name: str) -> Table | None:
        return next((t for t in self.tables if t.name == name), None)

    def metric(self, name: str) -> Metric | None:
        return next((m for m in self.metrics if m.name == name), None)

    def column(self, ref: str) -> tuple[Table, Column] | None:
        """Find ``table.column``; a ``@foreign_key`` suffix is ignored here."""
        table_name, _, column_name = ref.partition("@")[0].partition(".")
        table = self.table(table_name)
        column = table.column(column_name) if table else None
        return (table, column) if table and column else None

    def outgoing(self) -> dict[str, list[Relationship]]:
        edges: dict[str, list[Relationship]] = defaultdict(list)
        for rel in self.relationships:
            if rel.active and rel.table != rel.parent:
                edges[rel.table].append(rel)
                table = self.table(rel.table)
                if table and table.key == [rel.column]:
                    # One row on each side, such as a table that gives each film its category:
                    # following it backwards can't repeat a row either.
                    back = {"table": rel.parent, "column": rel.parent_column}
                    back |= {"parent": rel.table, "parent_column": rel.column}
                    edges[rel.parent].append(rel.model_copy(update=back))
        return edges

    def paths(self, start: str, end: str, via: str | None = None) -> list[list[Relationship]]:
        """All shortest many-to-one paths. Following only these can never repeat a row."""
        if start == end and via is None:
            return [[]]
        edges = self.outgoing()
        frontier: list[list[Relationship]] = [[]]
        for _ in range(6):
            longer: list[list[Relationship]] = []
            for path in frontier:
                here = path[-1].parent if path else start
                seen = {start, *(r.parent for r in path)}
                longer += [[*path, r] for r in edges[here] if r.parent not in seen]
            found = [
                p
                for p in longer
                if p[-1].parent == end and (via is None or any(r.column == via for r in p))
            ]
            if found:
                return found
            frontier = longer
        return []

    def to_yaml(self) -> str:
        data = self.model_dump(mode="json", exclude_defaults=True)
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)

    @classmethod
    def from_yaml(cls, path: Path) -> SemanticModel:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    def to_mermaid(self) -> str:
        lines = ["erDiagram"]
        lines += [
            f"  {r.parent} ||--o{{ {r.table} : {r.column}" for r in self.relationships if r.active
        ]
        joined = {t for r in self.relationships if r.active for t in (r.table, r.parent)}
        lines += [f"  {t.name}" for t in self.tables if t.name not in joined]
        return "\n".join(lines)
