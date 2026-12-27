"""Decide what each column is for, and which numbers may be added up."""

from __future__ import annotations

import datetime

import duckdb

from ..model import Additivity, Column, Role, SemanticModel, Table
from ..text import quote, tokens
from .structure import is_id
from .words import (
    ADDITIVE,
    BOOKKEEPING_DATES,
    DETAIL,
    GOOD_DATES,
    GROUPS,
    MEASURE_NAMES,
    MOVEMENT_TABLE,
    NOT_ADDITIVE,
    SNAPSHOT,
    SNAPSHOT_TABLE,
    SPLIT_ALL,
    WEAK_DATES,
)

MAX_EXAMPLES = 30


def additivity_of(table: Table, column: Column) -> Additivity:
    words, table_words = set(tokens(column.name)), set(tokens(table.name))
    has_time = any(
        c.type in {"date", "timestamp"} and not set(tokens(c.name)) & BOOKKEEPING_DATES
        for c in table.columns
    )
    per_unit = bool(words & {"unit", "list", "standard", "per"} and words & {"cost", "price"})
    if per_unit or (words & NOT_ADDITIVE and "total" not in words):
        return Additivity.NONE
    if words & MEASURE_NAMES and any(set(tokens(c.name)) & SPLIT_ALL for c in table.columns):
        return Additivity.NONE  # a table of mixed readings: temperature, humidity, pressure
    if "cost" in words and not has_time and table.key:
        return Additivity.NONE  # the cost of one product, in a product list
    if "discount" in words and "amount" not in words:
        return Additivity.NONE
    if words & {"margin"} and "amount" not in words:
        return Additivity.NONE
    if words & SNAPSHOT:
        return Additivity.SNAPSHOT
    if table_words & SNAPSHOT_TABLE and not table_words & MOVEMENT_TABLE:
        return Additivity.SNAPSHOT
    return Additivity.FULL


def assign_roles(con: duckdb.DuckDBPyConnection, model: SemanticModel) -> None:
    links = {(r.table, r.column) for r in model.relationships if r.active}
    suggested = {(r.table, r.column) for r in model.relationships if not r.active}
    for table in model.tables:
        for column in table.columns:
            column.role = _role(table, column, (table.name, column.name) in links)
            if column.role is Role.MEASURE and (table.name, column.name) in suggested:
                column.role = Role.DETAIL
            name = quote(column.name)
            if column.role is Role.TIME:
                row = con.execute(
                    f"SELECT min({name})::DATE, max({name})::DATE FROM {quote(table.name)}"
                ).fetchone()
                if row and isinstance(row[0], datetime.date):
                    column.first, column.last = row
            if column.role is Role.DIMENSION and column.distinct <= MAX_EXAMPLES:
                rows = con.execute(
                    f"SELECT {name}::VARCHAR FROM {quote(table.name)} WHERE {name} IS NOT NULL"
                    " GROUP BY 1 ORDER BY count(*) DESC, 1"
                ).fetchall()
                column.values = [r[0] for r in rows]
        _label(table)
    for table in model.tables:
        table.default_time = _default_time(model, table)
        table.snapshot_date = _snapshot_date(con, table)


def _role(table: Table, column: Column, linked: bool) -> Role:
    words = set(tokens(column.name))
    if table.key == [column.name]:
        return Role.KEY
    if linked:
        return Role.FOREIGN_KEY
    if column.type in {"date", "timestamp"}:
        return Role.TIME
    if column.type == "boolean":
        return Role.DIMENSION
    if column.type in {"integer", "number"}:
        if is_id(column.name) or words & DETAIL:
            return Role.DETAIL
        measure_words = words & (ADDITIVE | NOT_ADDITIVE | SNAPSHOT)
        small = column.type == "integer" and not measure_words
        return (
            Role.DIMENSION if small and (words & GROUPS or column.distinct <= 2) else Role.MEASURE
        )
    if words & DETAIL:
        return Role.DETAIL
    return Role.DIMENSION


def _label(table: Table) -> None:
    """The column that names a row to a person, such as the customer's name."""
    entity = tokens(table.entity)
    choices = [
        ["name"], [*entity, "name"], [entity[-1], "name"], ["full", "name"], ["company", "name"],
        ["title"], entity, [entity[-1]], ["company"], [*entity, "description"], ["description"],
        [*entity, "title"], ["label"],
    ]  # fmt: skip
    texts = {tuple(tokens(c.name)): c for c in table.columns if c.type == "text"}
    for words in choices:
        column = texts.get(tuple(words))
        if column and column.distinct >= 0.5 * table.rows:
            table.label_column = column.name
            table.label_unique = column.distinct + min(column.nulls, 1) >= table.rows
            if column.role is Role.DETAIL:
                column.role = Role.DIMENSION
            return


def _default_time(model: SemanticModel, table: Table) -> str | None:
    """The date that "in 2024" refers to, in the table itself or in a table it points to."""
    best: tuple[float, str] | None = None
    for candidate in model.tables:
        paths = model.paths(table.name, candidate.name)
        if not paths:
            continue
        distance = len(paths[0])
        for position, column in enumerate(candidate.columns):
            if column.role is not Role.TIME:
                continue
            words = set(tokens(column.name))
            if words & BOOKKEEPING_DATES:
                continue
            score = distance * 1.5 + position * 0.01 + column.nulls / max(candidate.rows, 1)
            score += 2 if words & WEAK_DATES else 0
            score -= 1 if words & GOOD_DATES or words <= {"date", "timestamp", "day"} else 0
            # An order line has no use for its product's launch date.
            if distance and words & WEAK_DATES:
                continue
            if best is None or score < best[0]:
                best = (score, f"{candidate.name}.{column.name}")
    return best[1] if best else None


def _snapshot_date(con: duckdb.DuckDBPyConnection, table: Table) -> str | None:
    """The date column of a table that repeats the same items at every date."""
    if not table.default_time or not table.default_time.startswith(f"{table.name}."):
        return None
    date_column = table.default_time.partition(".")[2]
    column = table.column(date_column)
    if not column or column.distinct < 2 or table.rows / column.distinct < 1.5:
        return None
    items = [
        c.name
        for c in table.columns
        if c.name != date_column and (c.role is Role.FOREIGN_KEY or is_id(c.name))
    ]
    groups = [c.name for c in table.columns if c.role is Role.DIMENSION]
    for chosen in (items, [*items, *groups]):  # stock per product, or per product and warehouse
        chosen = [i for i in chosen if table.key != [i]]
        if chosen and _repeats_by_date(con, table, date_column, chosen):
            return date_column
    return None


def _repeats_by_date(
    con: duckdb.DuckDBPyConnection, table: Table, date_column: str, items: list[str]
) -> bool:
    """Every item appears once per date, and most items on several dates."""
    listed = ", ".join(map(quote, [date_column, *items]))
    only_items = ", ".join(map(quote, items))
    row = con.execute(
        f"SELECT count(DISTINCT ({listed})), count(DISTINCT ({only_items})) FROM"
        f" {quote(table.name)}"
    ).fetchone()
    return row is not None and row[0] == table.rows and row[1] * 1.5 <= table.rows
