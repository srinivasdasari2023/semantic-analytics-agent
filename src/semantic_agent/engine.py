"""Runs checked questions on the data."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from . import ingest
from .compiler import AmbiguousPath, Compiled, Compiler, QueryError, ResultColumn, reachable
from .detect import detect
from .detect.metrics import build_metrics
from .detect.roles import assign_roles
from .model import Additivity, Role, SemanticModel
from .query import Period, SemanticQuery, described
from .text import quote, tokens

TIMEOUT_SECONDS = 30
MAX_ROWS = 1000
# Columns that describe a person rather than a part of the business.
PERSONAL = {"title", "courtesy", "first", "last", "postal", "contact", "zip", "extension"}


@dataclass
class Result:
    query: SemanticQuery
    columns: list[ResultColumn]
    rows: list[tuple[Any, ...]]
    sql: str
    params: dict[str, Any]
    notes: list[str] = field(default_factory=list)
    period: Period | None = None
    previous: Period | None = None
    truncated: bool = False
    matched: int | None = None  # how many records there are, when only the first are listed
    driver: str | None = None  # for driver questions: the group that explains most

    def column(self, kind: str) -> int | None:
        return next((i for i, c in enumerate(self.columns) if c.kind == kind), None)


def plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date()
    return value


class Engine:
    def __init__(self, con: duckdb.DuckDBPyConnection, model: SemanticModel) -> None:
        self.con = con
        self.model = model

    @classmethod
    def from_files(cls, paths: Iterable[Path], model_file: Path | None = None) -> Engine:
        con = ingest.connect()
        loaded = ingest.load(con, paths)
        model = detect(con, loaded)
        if model_file:
            model = SemanticModel.from_yaml(model_file)
        engine = cls(con, model)
        engine.check_model()
        ingest.lock(con)
        return engine

    def check_model(self) -> None:
        """A model can be edited by hand, so make sure it still fits the data."""
        present = {
            (row[0], row[1])
            for row in self.con.execute(
                "SELECT table_name, column_name FROM duckdb_columns() WHERE NOT internal"
            ).fetchall()
        }
        for table in self.model.tables:
            for column in table.columns:
                if (table.name, column.name) not in present:
                    raise QueryError(f"The model names {table.name}.{column.name}, which is gone.")
        for rel in self.model.relationships:
            if not rel.active:
                continue
            ends = {(rel.table, rel.column), (rel.parent, rel.parent_column)}
            if not ends <= present:
                raise QueryError(f"The model links {rel.table}.{rel.column} to a missing column.")
            row = self.con.execute(
                f"SELECT count({quote(rel.parent_column)}) ="
                f" count(DISTINCT {quote(rel.parent_column)}) FROM {quote(rel.parent)}"
            ).fetchone()
            if not row or not row[0]:
                raise QueryError(
                    f"{rel.parent}.{rel.parent_column} has repeated values. Joining to it would"
                    " count rows more than once, so the model can't be used."
                )

    def confirm(self, table: str, column: str) -> None:
        """Use a suggested relationship from now on."""
        for rel in self.model.relationships:
            if (rel.table, rel.column) == (table, column) and not rel.active:
                rel.active = True
                self.check_model()
                self.model.metrics.clear()
                assign_roles(self.con, self.model)
                build_metrics(self.con, self.model)
                return
        raise QueryError("There is no such suggestion.")

    def run(self, query: SemanticQuery) -> Result:
        if query.kind == "drivers":
            return self._drivers(query)
        compiled = Compiler(self.model).compile(query)
        result = self._execute(query, compiled)
        cut = query.kind == "without" and len(result.rows) == MAX_ROWS
        if cut or (query.kind == "rows" and query.limit is None):
            everything = compiled.sql.rpartition(" LIMIT ")[0]
            counted = self.con.cursor().execute(
                f"SELECT count(*) FROM ({everything})", compiled.params
            )
            result.matched = (counted.fetchone() or (0,))[0]
        return result

    def _execute(self, query: SemanticQuery, compiled: Compiled) -> Result:
        cursor = self.con.cursor()
        timer = threading.Timer(TIMEOUT_SECONDS, cursor.interrupt)
        timer.start()
        try:
            cursor.execute(compiled.sql, compiled.params)
            rows = cursor.fetchmany(MAX_ROWS + 1)
        except duckdb.InterruptException:
            raise QueryError(f"This took longer than {TIMEOUT_SECONDS} seconds.") from None
        except duckdb.Error as error:
            reason = str(error).partition("\n")[0]
            raise QueryError(f"That can't be calculated on this data: {reason}") from error
        finally:
            timer.cancel()
            cursor.close()
        return Result(
            query=query,
            columns=compiled.columns,
            rows=[tuple(plain(v) for v in row) for row in rows[:MAX_ROWS]],
            sql=compiled.sql,
            params=compiled.params,
            notes=compiled.notes,
            period=compiled.period,
            previous=compiled.previous,
            truncated=len(rows) > MAX_ROWS,
        )

    def _drivers(self, query: SemanticQuery) -> Result:
        """Find the group whose members explain a change best.

        If every member had changed by the same percentage, a split would explain nothing. The
        score is the part of the change that differs from that, compared with the total.
        """
        if not query.metrics:
            raise QueryError("Which figure should be explained?")
        metric = self.model.metric(query.metrics[0].name)
        if metric is None or metric.additivity is not Additivity.FULL or metric.agg == "ratio":
            raise QueryError("Only amounts and counts can be split into the parts of a change.")
        if query.compare == "none":
            query = query.model_copy(update={"compare": "previous_period"})
        fixed = {f.field for f in query.filters}
        candidates = query.group_by or [
            f"{t.name}.{c.name}"
            for t in self.model.tables
            for c in t.columns
            if (c.role is Role.DIMENSION or c.name == t.label_column)
            and 2 <= c.distinct <= 200
            and not (set(tokens(c.name)) & PERSONAL and c.name != t.label_column)
            and f"{t.name}.{c.name}" not in fixed
            and reachable(self.model, metric.table, f"{t.name}.{c.name}")
        ]
        best: tuple[float, Result] | None = None
        tried = 0
        candidates = candidates[:25]
        for ref in candidates:  # grows when a group can be reached in several ways
            attempt = query.model_copy(
                update={
                    "kind": "summary",
                    "metrics": query.metrics[:1],
                    "group_by": [ref],
                    "grain": None,
                    "limit": None,
                }
            )
            try:
                result = self.run(attempt)
            except AmbiguousPath as error:
                candidates += [option for option, _ in error.options]
                continue
            except QueryError as error:
                if len(candidates) == 1 or "period" in str(error):
                    raise
                continue
            tried += 1
            now, before = result.column("metric"), result.column("previous")
            assert now is not None and before is not None
            pairs = [(row[now] or 0, row[before] or 0) for row in result.rows]
            old, change = sum(b for _, b in pairs), sum(a - b for a, b in pairs)
            surprise = sum(abs(a - b - change * (b / old if old else 0)) for a, b in pairs)
            # Many small groups differ by chance, so a shorter list wins when scores are close.
            score = surprise / (len(pairs) ** 0.5 or 1)
            if best is None or score > best[0]:
                best = (score, result)
        if best is None:
            raise QueryError("There is no group that could explain this change.")
        result = best[1]
        change_at = result.column("change")
        assert change_at is not None
        total = sum(row[change_at] or 0 for row in result.rows)
        result.rows.sort(key=lambda row: (row[change_at] or 0) * (1 if total < 0 else -1))
        result.driver = result.columns[0].label
        result.notes.append(
            f"Compared {tried} possible groups with {described(result.previous)}. This shows where"
            " the change happened, not what caused it."
        )
        return result


def iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date | datetime) else value
