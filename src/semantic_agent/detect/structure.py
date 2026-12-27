"""Find what one row of each table is, and how the tables connect."""

from __future__ import annotations

import itertools
import re

import duckdb

from ..ingest import Loaded, LoadedTable
from ..model import Additivity, Column, Relationship, Table
from ..text import KEY_WORDS, canonical, label, quote, singular, tokens
from .words import ADDITIVE, DETAIL, MEASURE_NAMES, NOT_ADDITIVE, SNAPSHOT

TYPES = {"BIGINT": "integer", "INTEGER": "integer", "SMALLINT": "integer", "TINYINT": "integer"}
TYPES |= {"UINTEGER": "integer", "USMALLINT": "integer", "UTINYINT": "integer"}
TYPES |= {"DOUBLE": "number", "VARCHAR": "text", "BOOLEAN": "boolean", "DATE": "date"}
TYPES |= {"TIMESTAMP": "timestamp"}

NOT_LINKS = DETAIL | MEASURE_NAMES | ADDITIVE | NOT_ADDITIVE | SNAPSHOT
ACTIVE = 0.7  # confidence needed before a relationship is used without being confirmed
SUGGESTED = 0.4
MIN_REPEATED_GROUPS = 30


def is_id(name: str) -> bool:
    words = tokens(name)
    if words == ["number"] or words[:1] == ["number"]:
        return False  # "num_employees" counts something
    return bool(words) and words[-1] in KEY_WORDS and not set(words) & {"postal", "zip", "phone"}


def entity_name(table: str) -> str:
    words = [w for w in label(table).split() if not re.fullmatch(r"n|\d+", w)]
    drop = {"dim", "fact", "fct", "tbl", "table", "stg", "vw", "raw", "master", "list", "data"}
    kept = [w for w in words if w not in drop] or words or ["row"]
    return " ".join([*kept[:-1], singular(kept[-1])])


def add_full_names(con: duckdb.DuckDBPyConnection, loaded: LoadedTable) -> None:
    """People tables often have only a first and a last name. Add one readable name."""
    names = [row[0] for row in con.execute(f"DESCRIBE {quote(loaded.name)}").fetchall()]
    by_words = {tuple(tokens(n)): n for n in names}
    first, last = by_words.get(("first", "name")), by_words.get(("last", "name"))
    if not first or not last or {("name",), ("full", "name"), ("company", "name")} & set(by_words):
        return
    con.execute(f"ALTER TABLE {quote(loaded.name)} ADD COLUMN full_name VARCHAR")
    con.execute(
        f"UPDATE {quote(loaded.name)} SET full_name ="
        f" nullif(trim(concat_ws(' ', {quote(first)}, {quote(last)})), '')"
    )
    loaded.source_names["full_name"] = "first and last name"


def profile(con: duckdb.DuckDBPyConnection, loaded: LoadedTable) -> Table:
    described = con.execute(f"DESCRIBE {quote(loaded.name)}").fetchall()
    parts = ["count(*)"]
    for name, *_ in described:
        parts += [f"count(DISTINCT {quote(name)})", f"count(*) - count({quote(name)})"]
    stats = con.execute(f"SELECT {', '.join(parts)} FROM {quote(loaded.name)}").fetchone() or ()
    columns = [
        Column(
            name=row[0],
            source_name=loaded.source_names.get(row[0], row[0]),
            type=TYPES.get(row[1], "number" if row[1].startswith("DECIMAL") else "text"),
            distinct=stats[1 + 2 * i],
            nulls=stats[2 + 2 * i],
        )
        for i, row in enumerate(described)
    ]
    return Table(
        name=loaded.name,
        source=loaded.source,
        entity=entity_name(loaded.name),
        rows=stats[0],
        columns=columns,
    )


# --- Keys -------------------------------------------------------------------------------------


def find_key(con: duckdb.DuckDBPyConnection, table: Table) -> list[str]:
    """The columns that identify one row, or an empty list."""
    entity = canonical(table.entity)
    best: tuple[int, str] | None = None
    for position, column in enumerate(table.columns):
        if column.nulls or column.distinct != table.rows or column.type not in {"integer", "text"}:
            continue
        words = canonical(column.name)
        if words == ["id"] or (is_id(column.name) and set(words[:-1]) & set(entity)):
            rank = 0
        elif is_id(column.name):
            rank = 1
        elif column.type == "text" and not set(tokens(column.name)) & DETAIL and position < 3:
            rank = 2
        else:
            continue
        if best is None or rank < best[0]:
            best = (rank, column.name)
    if best:
        return [best[1]]
    parts = [
        c.name
        for c in table.columns
        if not c.nulls and c.distinct > 1 and (is_id(c.name) or c.type in {"date", "text"})
        and not set(tokens(c.name)) & DETAIL
    ][:8]  # fmt: skip
    for size in (2, 3):
        for combination in itertools.combinations(parts, size):
            listed = ", ".join(map(quote, combination))
            row = con.execute(
                f"SELECT count(*) FROM (SELECT DISTINCT {listed} FROM {quote(table.name)})"
            ).fetchone()
            if row and row[0] == table.rows and table.rows > 1:
                return list(combination)
    return []


# --- Relationships ----------------------------------------------------------------------------


def _name_evidence(child: Column, parent: Table, key: Column) -> tuple[float, str]:
    """How strongly the names say that ``child`` points to ``parent``."""
    child_words, key_words = canonical(child.name), canonical(key.name)
    entity = canonical(parent.entity)
    key_names_entity = bool(set(key_words) - KEY_WORDS)
    base = [w for w in child_words if w not in KEY_WORDS]
    if child_words == key_words and key_names_entity:
        if set(key_words) & set(entity):
            return 1.0, "same column name, named after the table"
        return 0.9, "same column name"
    if base and base == entity:
        return 1.0, "named after the table"
    if key_names_entity and child_words[-len(key_words) :] == key_words:
        return 0.95, "ends with the key's name"
    if base and base[-1] == entity[-1]:
        return 0.85, "ends with the table's name"
    if base and set(base) & set(entity) and is_id(child.name):
        return 0.75, "mentions the table"
    boss = {"manager", "supervisor", "boss"} & set(base) or tokens(child.name) == ["report", "to"]
    if boss and entity[-1] == "employee":
        return 0.85, "a manager is an employee"
    roots = [w for w in base if len(w) >= 4]
    if any(entity[-1].startswith(r) or r.startswith(entity[-1]) for r in roots):
        return 0.6, "similar name"
    return 0.0, ""


def _names(column: Column, table: Table) -> bool:
    """Whether a key is named after its own table: film_id in film, not in film_category."""
    return [w for w in canonical(column.name) if w not in KEY_WORDS] == canonical(table.entity)


def find_relationships(con: duckdb.DuckDBPyConnection, tables: list[Table]) -> list[Relationship]:
    found: list[Relationship] = []
    for table in tables:
        for column in table.columns:
            if column.type not in {"integer", "text"} or not column.distinct:
                continue
            words = set(tokens(column.name))
            if column.name == "id" or (not is_id(column.name) and words & NOT_LINKS):
                continue
            best = _best_parent(con, tables, table, column)
            if best:
                found.append(best)
    return found


def _best_parent(
    con: duckdb.DuckDBPyConnection, tables: list[Table], table: Table, column: Column
) -> Relationship | None:
    best: Relationship | None = None
    own_key = table.key == [column.name]
    for parent in tables:
        for key in parent.columns:
            single = parent.key == [key.name]
            unique_name = (
                key.type == "text"
                and not key.nulls
                and key.distinct == parent.rows
                and set(canonical(key.name)) <= {"name", "code", "sku", *canonical(parent.entity)}
            )
            if not (single or unique_name) or key.type != column.type:
                continue
            if parent.name == table.name and key.name == column.name:
                continue
            name, reason = _name_evidence(column, parent, key)
            if own_key and (name < 1 or _names(column, table)):
                continue
            if name == 0 and (column.type == "integer" or parent.rows < 10 or column.distinct < 5):
                continue
            row = con.execute(
                f"SELECT count(*) FILTER (WHERE v IN (SELECT {quote(key.name)} FROM"
                f" {quote(parent.name)})) FROM (SELECT DISTINCT {quote(column.name)} AS v FROM"
                f" {quote(table.name)} WHERE {quote(column.name)} IS NOT NULL)"
            ).fetchone()
            coverage = (row[0] if row else 0) / column.distinct
            if coverage < 0.5:
                continue
            # Shared text values are evidence. Shared small integers are not: 1, 2, 3 fit any key.
            values = coverage * (0.8 if column.type == "text" else 0.2)
            confidence = round((1 - (1 - 0.9 * name) * (1 - values)) * coverage**0.5, 2)
            if confidence < SUGGESTED or (best and confidence <= best.confidence):
                continue
            evidence = f"{coverage:.0%} of values found" + (f"; {reason}" if reason else "")
            best = Relationship(
                table=table.name,
                column=column.name,
                parent=parent.name,
                parent_column=key.name,
                coverage=round(coverage, 4),
                confidence=confidence,
                evidence=evidence,
                active=confidence >= ACTIVE,
            )
    return best


# --- Tables that mix two levels of detail -----------------------------------------------------


def split_mixed_levels(con: duckdb.DuckDBPyConnection, loaded: Loaded, table: Table) -> bool:
    """Separate order-level columns that are repeated on every order line.

    In a flat export, an order's freight is written on each of its lines. Summing it would count
    it several times. The repeated columns move to a table of their own with one row per order.
    """
    from .roles import additivity_of  # here because roles also needs this module

    ids = [
        c
        for c in table.columns
        if is_id(c.name) and not c.nulls and MIN_REPEATED_GROUPS <= c.distinct < table.rows / 1.1
    ]
    amounts = [
        c
        for c in table.columns
        if c.type in {"integer", "number"}
        and c.distinct > 2
        and not is_id(c.name)
        and additivity_of(table, c) is not Additivity.NONE
    ]
    if not ids or not amounts:
        return False
    for candidate in sorted(ids, key=lambda c: c.distinct):
        others = [c for c in table.columns if c.name != candidate.name]
        checks = ", ".join(
            f"count(*) FILTER (WHERE n > 1 AND NOT same_{i})" for i in range(len(others))
        )
        inner = ", ".join(
            f"count(DISTINCT {quote(c.name)}) <= 1 AND count({quote(c.name)}) IN (0, count(*))"
            f" AS same_{i}"
            for i, c in enumerate(others)
        )
        row = con.execute(
            f"SELECT count(*) FILTER (WHERE n > 1), {checks} FROM"
            f" (SELECT count(*) AS n, {inner} FROM {quote(table.name)}"
            f" GROUP BY {quote(candidate.name)})"
        ).fetchone()
        if not row or row[0] < MIN_REPEATED_GROUPS:
            continue
        constant = [c for c, changing in zip(others, row[1:], strict=True) if not changing]
        moved = [c for c in constant if c.name in {a.name for a in amounts}]
        if not moved or len(constant) == len(others):
            continue
        base = [w for w in tokens(candidate.name) if w not in KEY_WORDS] or [candidate.name]
        name = "_".join([*base[:-1], base[-1]]) + "s"
        taken = {t.name for t in loaded.tables}
        name = name if name not in taken else f"{table.name}_{name}"
        columns = ", ".join(quote(c.name) for c in [candidate, *constant])
        con.execute(
            f"CREATE TABLE {quote(name)} AS SELECT DISTINCT {columns} FROM {quote(table.name)}"
        )
        for column in constant:
            con.execute(f"ALTER TABLE {quote(table.name)} DROP COLUMN {quote(column.name)}")
        source = next(t for t in loaded.tables if t.name == table.name)
        names = {c.name: c.source_name for c in [candidate, *constant]}
        loaded.tables.append(LoadedTable(name, table.source, names))
        for column in constant:
            source.source_names.pop(column.name, None)
        listed = ", ".join(c.name for c in moved)
        loaded.notes.append(
            f"{table.source}: {listed} repeats on every row of the same {candidate.name}, so it is"
            f" counted once per {candidate.name} (table {name})."
        )
        return True
    return False
