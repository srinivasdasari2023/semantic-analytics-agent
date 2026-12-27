"""Detection of keys, relationships, roles and metrics."""

from __future__ import annotations

import duckdb

from ..ingest import Loaded
from ..model import SemanticModel
from .metrics import build_metrics
from .roles import assign_roles
from .structure import (
    add_full_names,
    find_key,
    find_relationships,
    profile,
    split_mixed_levels,
)

__all__ = ["detect"]


def detect(con: duckdb.DuckDBPyConnection, loaded: Loaded) -> SemanticModel:
    """Work out the semantic model of loaded tables. These are rules, not an AI model."""
    for source in loaded.tables:
        add_full_names(con, source)
    index = 0
    while index < len(loaded.tables):  # splitting a table adds another one to look at
        if not split_mixed_levels(con, loaded, profile(con, loaded.tables[index])):
            index += 1
    tables = [profile(con, table) for table in loaded.tables]
    for table in tables:
        table.key = find_key(con, table)
        id_column = next(
            (c for c in table.columns if c.name in {"id", f"{table.entity.replace(' ', '_')}_id"}),
            None,
        )
        if id_column and table.key != [id_column.name] and table.rows > id_column.distinct:
            loaded.notes.append(
                f"{table.source}: {id_column.name} is not unique ({table.rows:,} rows,"
                f" {id_column.distinct:,} values), so other tables can't be joined to it."
            )
    model = SemanticModel(tables=tables, notes=loaded.notes)
    model.relationships = find_relationships(con, tables)
    assign_roles(con, model)
    build_metrics(con, model)
    return model
