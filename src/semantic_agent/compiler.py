"""Turn a checked question into SQL that cannot count a row twice.

Three rules do the work:

1. Each metric is aggregated in its own table before results from different tables meet.
2. Joins only follow many-to-one relationships, so a join never repeats a row.
3. A level such as stock is taken at the last date of each period, not added over dates.

A question that would need any other join is refused with a reason.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from .model import Additivity, Column, Metric, Relationship, Role, SemanticModel, Table
from .query import Filter, MetricRef, Period, SemanticQuery
from .text import a, join_words, label, plural, quote

GRAINS = ("day", "week", "month", "quarter", "year")
OPERATORS = {"=", "!=", ">", ">=", "<", "<="}


class QueryError(ValueError):
    """The question can't be answered from this data. The message says why, in plain words."""


class AmbiguousPath(QueryError):
    """Two tables are linked in more than one way and the question doesn't say which."""

    def __init__(self, message: str, field: str, options: list[tuple[str, str]]) -> None:
        super().__init__(message)
        self.field = field
        self.options = options  # (field reference, words for a person)


@dataclass
class ResultColumn:
    name: str
    label: str
    kind: str  # group, time, metric, previous, change, change_percent, share, running
    unit: str = ""
    metric: str | None = None


@dataclass
class Compiled:
    sql: str
    params: dict[str, Any]
    columns: list[ResultColumn]
    notes: list[str]
    period: Period | None = None  # the period used, after limiting it to the data
    previous: Period | None = None


@dataclass
class Leaf:
    """One aggregate that is calculated from a single table."""

    alias: str
    metric: Metric
    agg: str
    base: str
    distinct: str | None = None  # "table.column" to count distinct values of


@dataclass
class _Scope:
    """A FROM clause that grows as columns of related tables are needed."""

    model: SemanticModel
    base: str
    aliases: dict[tuple[tuple[str, str], ...], str] = field(default_factory=dict)
    joins: list[str] = field(default_factory=list)

    def column(self, ref: str) -> str:
        target, _, via = ref.partition("@")
        table, _, name = target.partition(".")
        path = find_path(self.model, self.base, table, via or None, name)
        return f"{self.alias(path)}.{quote(name)}"

    def alias(self, path: Sequence[Relationship]) -> str:
        here = "t"
        steps: tuple[tuple[str, str], ...] = ()
        for rel in path:
            steps = (*steps, (rel.table, rel.column))
            if steps not in self.aliases:
                self.aliases[steps] = f"j{len(self.aliases) + 1}"
                alias = self.aliases[steps]
                self.joins.append(
                    f"LEFT JOIN {quote(rel.parent)} AS {alias} ON {here}.{quote(rel.column)}"
                    f" = {alias}.{quote(rel.parent_column)}"
                )
            here = self.aliases[steps]
        return here

    def sql(self) -> str:
        return " ".join([f"FROM {quote(self.base)} AS t", *self.joins])


def find_path(
    model: SemanticModel, base: str, table: str, via: str | None = None, column: str = ""
) -> list[Relationship]:
    paths = _paths(model, base, table, via)
    if not paths:
        start, end = _entity(model, base), _entity(model, table)
        found = model.column(f"{table}.{column}")
        named = found and found[1].name == found[0].label_column
        what = end if named or not column else f"{end} {label(column).removeprefix(end).strip()}"
        raise QueryError(
            f"{_names(model, base)} can't be split by {what}: no link says which"
            f" single {end} each {start} belongs to, so totals would be counted more than once."
        )
    if len(paths) > 1:
        options = []
        for path in paths:
            others = {r.column for p in paths if p is not path for r in p}
            step = next((r for r in path if r.column not in others), path[0])
            options.append((f"{table}.{column}@{step.column}", _step_words(step.column)))
        raise AmbiguousPath(
            f"{_entity(model, base).capitalize()} data links to {_entity(model, table)} in"
            f" {len(paths)} ways: {join_words([words for _, words in options], 'or')}.",
            f"{table}.{column}",
            options,
        )
    return paths[0]


def _paths(
    model: SemanticModel, base: str, table: str, via: str | None
) -> list[list[Relationship]]:
    """Paths through the chosen link, or all paths for a table that doesn't have that link.

    In "revenue and target by region (by customer)", targets link to regions directly.
    """
    return model.paths(base, table, via) or (model.paths(base, table) if via else [])


def _step_words(column: str) -> str:
    words = label(column)
    for suffix in (" id", " key", " code", " number"):
        words = words.removesuffix(suffix)
    return f"by {words}"


def _entity(model: SemanticModel, table: str) -> str:
    found = model.table(table)
    return found.entity if found else table


def _names(model: SemanticModel, table: str) -> str:
    found = model.table(table)
    return found.entities.capitalize() if found else table


def reachable(model: SemanticModel, base: str, ref: str) -> bool:
    target, _, via = ref.partition("@")
    return bool(_paths(model, base, target.partition(".")[0], via or None))


# --- Dates ------------------------------------------------------------------------------------


def add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def previous_period(period: Period, mode: str) -> Period:
    """The period to compare with: the one just before, or the same dates a year earlier."""
    if period.start is None or period.end is None:
        raise QueryError("A comparison needs a period with a start and an end.")
    start, after = period.start, period.end + timedelta(days=1)
    if mode == "previous_year":
        months = 12
    elif start.day == 1 and after.day == 1:
        months = (after.year - start.year) * 12 + after.month - start.month
    else:
        days = (after - start).days
        return Period(start=start - timedelta(days=days), end=start - timedelta(days=1))
    return Period(
        start=add_months(start, -months), end=add_months(after, -months) - timedelta(days=1)
    )


STEP = {"day": "1 DAY", "week": "7 DAY", "month": "1 MONTH", "quarter": "3 MONTH"}
STEP |= {"year": "1 YEAR"}


# --- Compiler ---------------------------------------------------------------------------------


class Compiler:
    def __init__(self, model: SemanticModel) -> None:
        self.model = model
        self.params: dict[str, Any] = {}
        self.notes: list[str] = []

    # Small helpers

    def _param(self, value: Any) -> str:
        name = f"p{len(self.params) + 1}"
        self.params[name] = value
        return f"${name}"

    def _note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def _lookup(self, ref: str) -> tuple[Table, Column]:
        found = self.model.column(ref)
        if not found:
            raise QueryError(f"There is no column {ref!r} in this data.")
        return found

    # Entry points

    def compile(self, query: SemanticQuery) -> Compiled:
        if query.kind == "without":
            return self._without(query)
        if query.kind == "rows":
            return self._rows(query)
        if query.kind == "drivers":
            raise QueryError("Driver questions are run one group at a time.")  # see engine.py
        return self._summary(query)

    # Metrics

    def _leaves(self, query: SemanticQuery) -> tuple[list[Leaf], list[tuple[ResultColumn, str]]]:
        """Break metrics into single-table aggregates, and say how to put them together again."""
        leaves: list[Leaf] = []
        outputs: list[tuple[ResultColumn, str]] = []
        used = [*query.group_by, *(f.field for f in query.filters)]

        def leaf(metric: Metric, agg: str) -> str:
            base, distinct = self._base(metric, agg, used, query)
            for known in leaves:
                if (known.metric.name, known.agg) == (metric.name, agg):
                    return known.alias
            leaves.append(Leaf(f"m{len(leaves) + 1}", metric, agg, base, distinct))
            return leaves[-1].alias

        def expression(metric: Metric, agg: str) -> str:
            if metric.agg not in {"ratio", "difference"}:
                return leaf(metric, agg)
            if agg not in {"default", metric.agg} and not (agg == "avg" and metric.agg == "ratio"):
                raise QueryError(f"{metric.label} is a calculated figure; it has no {agg}.")
            first, second = (self._metric(name) for name in metric.parts)
            left, right = expression(first, first.agg), expression(second, second.agg)
            if metric.agg == "difference":
                return f"({left} - {right})"
            return f"({left} / nullif({right}, 0)::DOUBLE)"

        for ref in query.metrics:
            metric, agg = self._resolve(ref)
            text = expression(metric, agg)
            if any(text == known for _, known in outputs):
                continue
            unit = "" if agg in {"count", "count_distinct"} else metric.unit
            outputs.append(
                (
                    ResultColumn(
                        f"m_{len(outputs) + 1}", metric_label(metric, agg), "metric", unit,
                        metric.name,
                    ),
                    text,
                )
            )  # fmt: skip
        if not outputs:
            raise QueryError("The question doesn't name anything to calculate.")
        return leaves, outputs

    def _metric(self, name: str) -> Metric:
        metric = self.model.metric(name)
        if metric is None:
            raise QueryError(f"There is no metric {name!r} in this data.")
        return metric

    def _resolve(self, ref: MetricRef) -> tuple[Metric, str]:
        metric = self.model.metric(ref.name)
        if metric is None:
            table, column = self._lookup(ref.name)
            if ref.agg not in {"count_distinct", "min", "max"}:
                raise QueryError(f"{label(column.name)} is not a number that can be added up.")
            metric = Metric(
                name=ref.name, label=label(column.name), table=table.name, agg=ref.agg,
                column=ref.name,
            )  # fmt: skip
            return metric, ref.agg
        if ref.agg == "default" or ref.agg == metric.agg:
            return metric, metric.agg
        if metric.agg == "count":
            raise QueryError(f"The {metric.label} is a count; it has no {ref.agg}.")
        if ref.agg == "avg" and metric.additivity is Additivity.FULL and not metric.parts:
            source = self.model.table(metric.table)
            self._note(f"The average is per {source.entity if source else 'row'}.")
        if ref.agg == "sum" and metric.additivity is Additivity.NONE:
            raise QueryError(
                f"Adding up {metric.label} has no meaning: it is {metric.reason.partition(':')[0]}."
                " Ask for the average, highest or lowest instead."
            )
        return metric, ref.agg

    def _base(
        self, metric: Metric, agg: str, used: list[str], query: SemanticQuery
    ) -> tuple[str, str | None]:
        """The table to aggregate, which for counts can be a table with more detail."""
        needs_time = bool(query.grain or query.period or query.time_field)
        distinct = metric.column if agg == "count_distinct" else None

        def fits(base: str) -> bool:
            table = self.model.table(base)
            time = query.time_field or (table.default_time if table else None)
            return all(reachable(self.model, base, ref) for ref in used) and (
                not needs_time or (time is not None and reachable(self.model, base, time))
            )

        if fits(metric.table) or agg not in {"count", "count_distinct"}:
            return metric.table, distinct
        table = self.model.table(metric.table)
        if table is None or (agg == "count" and len(table.key) != 1):
            return metric.table, distinct
        # "Customers by month": customers have no month, but their orders do.
        target = distinct or f"{table.name}.{table.key[0]}"
        children = [
            t
            for t in self.model.tables
            if t.name != table.name and self.model.paths(t.name, table.name) and fits(t.name)
        ]
        children.sort(key=lambda t: (len(self.model.paths(t.name, table.name)[0]), -t.rows))
        if not children:
            return metric.table, distinct
        child = children[0]
        what = table.entities if agg == "count" else plural_label(metric)
        self._note(f"Counted {what} that appear in {child.entities}, each once per group.")
        return child.name, target

    def _aggregate(self, leaf: Leaf, scope: _Scope) -> str:
        if leaf.distinct:
            return f"count(DISTINCT {scope.column(leaf.distinct)})"
        if leaf.agg == "count":
            return "count(*)"
        value = self._row_value(leaf.metric, scope)
        return f"{leaf.agg}({value})"

    def _row_value(self, metric: Metric, scope: _Scope) -> str:
        if metric.factors:
            parts = []
            for factor in metric.factors:
                column = f"{scope.column(factor.column)}::DOUBLE"
                parts.append(
                    f"(1 - coalesce({column}, 0) / {factor.one_minus:g})"
                    if factor.one_minus
                    else column
                )
            return " * ".join(parts)
        assert metric.column is not None
        _, column_info = self._lookup(metric.column)
        cast = "::INT" if column_info.type == "boolean" else ""
        return f"{scope.column(metric.column)}{cast}"

    # Filters

    def _condition(self, item: Filter, expression: str) -> str:
        _, column = self._lookup(item.field)
        if item.op == "is_missing":
            return f"{expression} IS NULL"
        if not item.values:
            raise QueryError(f"The filter on {label(column.name)} has no value.")
        if item.op == "contains":
            tests = [
                f"contains(lower({expression}::VARCHAR), lower({self._param(v)}))"
                for v in item.values
            ]
            return f"({' OR '.join(tests)})"
        values = [self._param(self._value(column, v)) for v in item.values]
        if item.op in {"=", "!="}:
            listed = ", ".join(values)
            if item.op == "=":
                return f"{expression} IN ({listed})"
            return f"({expression} IS NULL OR {expression} NOT IN ({listed}))"
        if item.op not in OPERATORS or len(values) != 1:
            raise QueryError(f"The filter on {label(column.name)} needs exactly one value.")
        return f"{expression} {item.op} {values[0]}"

    def _value(self, column: Column, text: str) -> Any:
        try:
            if column.type in {"integer", "number"}:
                number = float(text.replace(",", ""))
                return int(number) if number.is_integer() else number
            if column.type in {"date", "timestamp"}:
                return date.fromisoformat(text[:10])
        except ValueError:
            raise QueryError(f"{text!r} doesn't fit the column {label(column.name)}.") from None
        if column.type == "boolean":
            return text.strip().lower() in {"true", "yes", "y", "1", "t"}
        return text

    def _time(self, base: str, query: SemanticQuery) -> str:
        table = self.model.table(base)
        ref = query.time_field or (table.default_time if table else None)
        if ref is None:
            raise QueryError(
                f"{_names(self.model, base)} have no date, so they can't be selected or grouped"
                " by time."
            )
        if self._lookup(ref)[1].role is not Role.TIME:
            raise QueryError(f"{ref} is not a date.")
        return ref

    # Summary

    def _group(self, ref: str, scope: _Scope) -> str:
        """A group expression. Two customers with the same name stay two customers."""
        table, column = self._lookup(ref)
        expression = scope.column(ref)
        if column.name == table.label_column and not table.label_unique and len(table.key) == 1:
            name, key = quote(column.name), f"{expression.partition('.')[0]}.{quote(table.key[0])}"
            return (
                f"CASE WHEN {expression} IN (SELECT {name} FROM {quote(table.name)} GROUP BY 1"
                f" HAVING count(*) > 1) THEN {expression} || ' (' || {key} || ')'"
                f" ELSE {expression} END"
            )
        return expression

    def _part(
        self,
        query: SemanticQuery,
        base: str,
        leaves: list[Leaf],
        period: Period | None,
        shift: str = "",
        suffix: str = "",
    ) -> str:
        """SELECT that aggregates one table for one period."""
        scope = _Scope(self.model, base)
        groups = [f"{self._group(ref, scope)} AS g{i}" for i, ref in enumerate(query.group_by, 1)]
        where = [self._condition(f, scope.column(f.field)) for f in query.filters]
        time = ""
        if query.grain or period:
            time_ref = self._time(base, query)
            time = scope.column(time_ref)
            _, time_column = self._lookup(time_ref)
            self._note(f"Dates are by {label(time_column.name)}.")
        if period and period.start:
            where.append(f"{time} >= {self._param(period.start)}")
        if period and period.end:
            where.append(f"{time} < {self._param(period.end + timedelta(days=1))}")
        if query.grain:
            bucket = f"date_trunc('{query.grain}', {time})"
            groups.append(f"CAST({bucket}{shift} AS DATE) AS bucket")

        clause = f" WHERE {' AND '.join(where)}" if where else ""
        table = self.model.table(base)
        agg = leaves[0].agg
        snapshot = table.snapshot_date if table and not leaves[0].distinct else None
        if snapshot and leaves[0].metric.additivity is Additivity.SNAPSHOT and agg != "median":
            day = f"t.{quote(snapshot)}"
            name = leaves[0].metric.label.capitalize()
            if agg != "sum" or query.average_over:
                if query.average_over and query.average_over not in GRAINS:
                    raise QueryError(f"{name} can only be averaged over time.")
                self._note(f"{name} is a level: added up per {label(snapshot)}, then compared.")
                outer = agg if agg in {"min", "max"} else "avg"
                return self._two_steps(query, leaves, scope, groups, clause, day, outer, suffix)
            # The last date is found inside the same filters, once per bucket.
            by = f" GROUP BY date_trunc('{query.grain}', {day})" if query.grain else ""
            last = f"{day} IN (SELECT max({day}) {scope.sql()}{clause}{by})"
            clause = f"{clause} AND {last}" if clause else f" WHERE {last}"
            when = f"each {query.grain}" if query.grain else "the period"
            self._note(
                f"{name} is a level, so the figure is the one on the last {label(snapshot)} of"
                f" {when}, not a sum over dates."
            )
        elif query.average_over:
            unit = self._average_unit(query, scope, base)
            each = (
                query.average_over
                if query.average_over in GRAINS
                else _entity(self.model, query.average_over)
            )
            self._note(
                f"First a total per {each}, then the average of those totals."
                f" {a(each).capitalize()} without any rows is not counted."
            )
            return self._two_steps(query, leaves, scope, groups, clause, unit, "avg", suffix)
        parts = [f"{self._aggregate(leaf, scope)} AS {leaf.alias}{suffix}" for leaf in leaves]
        grouped = " GROUP BY ALL" if groups else ""
        return f"SELECT {', '.join([*groups, *parts])} {scope.sql()}{clause}{grouped}"

    def _two_steps(
        self,
        query: SemanticQuery,
        leaves: list[Leaf],
        scope: _Scope,
        groups: list[str],
        clause: str,
        unit: str,
        outer: str,
        suffix: str,
    ) -> str:
        """First a total per unit (a day, an order), then the average of those totals."""
        totals = []
        for leaf in leaves:
            summed = leaf if leaf.agg == "count" else replace(leaf, agg="sum")
            totals.append(f"{self._aggregate(summed, scope)} AS {leaf.alias}")
        select = ", ".join([*groups, f"{unit} AS unit", *totals])
        inner = f"SELECT {select} {scope.sql()}{clause} GROUP BY ALL"
        names = [f"g{i}" for i in range(1, len(query.group_by) + 1)]
        names += ["bucket"] if query.grain else []
        results = [f"{outer}({x.alias}) AS {x.alias}{suffix}" for x in leaves]
        grouped = " GROUP BY ALL" if names else ""
        return (
            f"SELECT {', '.join([*names, *results])} FROM ({inner}) WHERE unit IS NOT NULL{grouped}"
        )

    def _average_unit(self, query: SemanticQuery, scope: _Scope, base: str) -> str:
        over = query.average_over or ""
        if over in GRAINS:
            return f"date_trunc('{over}', {scope.column(self._time(base, query))})"
        table = self.model.table(over)
        if table is None or len(table.key) != 1:
            raise QueryError(f"An average per {over!r} is not possible in this data.")
        if table.name == base:
            return f"t.{quote(table.key[0])}"
        return scope.column(f"{over}.{table.key[0]}")

    def _summary(self, query: SemanticQuery) -> Compiled:
        query = self._keep_units_apart(query)
        leaves, outputs = self._leaves(query)
        if query.average_over and any(x.agg != "sum" and x.agg != "count" for x in leaves):
            raise QueryError("Only totals and counts can be averaged per group.")
        period, previous = self._periods(query, leaves)
        shift = ""
        if query.compare != "none" and query.grain:
            if query.compare == "custom":
                raise QueryError("Compare two periods as totals, or one period over time.")
            step = "1 YEAR" if query.compare == "previous_year" else STEP[query.grain]
            shift = f" + INTERVAL {step}"

        parts: list[str] = []
        groups: dict[tuple[Any, ...], list[Leaf]] = {}
        for leaf in leaves:
            level = leaf.metric.additivity is Additivity.SNAPSHOT
            groups.setdefault((leaf.base, level, leaf.agg if level else ""), []).append(leaf)
        for (base, *_), members in groups.items():
            parts.append(self._part(query, base, members, period))
            if query.compare != "none":
                parts.append(self._part(query, base, members, previous, shift, "_before"))

        names = [f"g{i}" for i in range(1, len(query.group_by) + 1)]
        names += ["bucket"] if query.grain else []
        sides = ["", "_before"] if query.compare != "none" else [""]
        merged = [f"max({x.alias}{s}) AS {x.alias}{s}" for s in sides for x in leaves]
        grouped = " GROUP BY ALL" if names else ""
        union = " UNION ALL BY NAME ".join(parts)
        ctes = [f"parts AS ({union})"]
        ctes.append(f"merged AS (SELECT {', '.join([*names, *merged])} FROM parts{grouped})")

        # A group without rows has a total of zero, but no average.
        def filled(text: str, side: str) -> str:
            def one(match: re.Match[str]) -> str:
                leaf = next(x for x in leaves if x.alias == match[0])
                zero = leaf.agg in {"sum", "count", "count_distinct"} and not query.average_over
                # Before the first bucket there is no data, which is not the same as zero.
                zero = zero and not (side and query.grain)
                return f"coalesce({leaf.alias}{side}, 0)" if zero else f"{leaf.alias}{side}"

            return re.sub(r"\bm\d+\b", one, text)

        columns = [self._group_column(ref, i) for i, ref in enumerate(query.group_by, 1)]
        if query.grain:
            columns.append(ResultColumn("bucket", query.grain, "time"))
        select = list(names)
        for column, text in outputs:
            select.append(f"{filled(text, '')} AS {column.name}")
            columns.append(column)
            if query.compare != "none":
                before, now = f"{column.name}_before", column.name
                select.append(f"{filled(text, '_before')} AS {before}")
                select.append(f"{now} - {before} AS {column.name}_change")
                unit = column.unit
                columns.append(ResultColumn(before, f"{column.label} before", "previous", unit))
                columns.append(ResultColumn(f"{column.name}_change", "change", "change", unit))
                if unit not in {"share", "percent"}:
                    percent = f"{column.name}_change_percent"
                    ratio = f"({now} - {before}) / nullif(abs({before}), 0)::DOUBLE"
                    select.append(f"{ratio} AS {percent}")
                    columns.append(ResultColumn(percent, "change %", "change_percent", "share"))
        ctes.append(f"figures AS (SELECT {', '.join(select)} FROM merged)")
        return self._finish(query, ctes, columns, period, previous)

    def _finish(
        self,
        query: SemanticQuery,
        ctes: list[str],
        columns: list[ResultColumn],
        period: Period | None,
        previous: Period | None,
    ) -> Compiled:
        """Shares, running totals, limits and order: everything that needs the whole result."""
        first = next(c for c in columns if c.kind == "metric")
        extra: list[str] = []
        split = self._split_index(query)
        if query.share:
            metric = self._metric(first.metric or "")
            if metric.additivity is Additivity.NONE or query.average_over:
                raise QueryError(f"A share of {metric.label} has no meaning: it can't be added up.")
            within = [f"g{split}"] if split else []
            within += ["bucket"] if query.grain and query.group_by else []
            over = f"PARTITION BY {', '.join(within)}" if within else ""
            total = f"sum({first.name}) OVER ({over})"
            extra.append(f"{first.name} / nullif({total}, 0)::DOUBLE AS share")
            columns.append(ResultColumn("share", "share of total", "share", "share"))
        if query.running_total:
            metric = self._metric(first.metric or "")
            if metric.additivity is not Additivity.FULL or not query.grain:
                raise QueryError(f"A running total of {metric.label} is not possible here.")
            names = [f"g{i}" for i in range(1, len(query.group_by) + 1)]
            over = f"PARTITION BY {', '.join(names)} " if names else ""
            extra.append(f"sum({first.name}) OVER ({over}ORDER BY bucket) AS running")
            columns.append(ResultColumn("running", "running total", "running", first.unit))
        ctes.append(f"complete AS (SELECT {', '.join(['*', *extra])} FROM figures)")

        where: list[str] = []
        if query.grain and query.compare != "none":
            # Shifted buckets can fall after the last real one.
            where.append("bucket IN (SELECT bucket FROM figures WHERE " + first.name + " <> 0)")
        for item in query.show_only:
            if item.field not in query.group_by:
                raise QueryError("Only groups in the result can be shown on their own.")
            where.append(self._condition(item, f"g{query.group_by.index(item.field) + 1}"))
        for condition in query.having:
            index = next(
                (i for i, m in enumerate(query.metrics, 1) if m.name == condition.metric), None
            )
            if index is None:
                raise QueryError("A condition must use one of the metrics in the question.")
            if condition.op not in OPERATORS:
                raise QueryError("That comparison is not supported.")
            where.append(f"m_{index} {condition.op} {self._param(condition.value)}")
        clause = f" WHERE {' AND '.join(where)}" if where else ""

        if query.count_groups:
            sql = f"WITH {', '.join(ctes)} SELECT count(*) AS n FROM complete{clause}"
            what = self._group_column(query.group_by[0], 1).label if query.group_by else "group"
            result = [ResultColumn("n", f"number of {plural(what)}", "metric")]
            return Compiled(sql, self.params, result, self.notes, period, previous)

        order = self._order(query, first)
        if query.limit and (query.limit_per or split):
            index = split
            if query.limit_per:
                if query.limit_per in query.group_by:
                    index = query.group_by.index(query.limit_per) + 1
                elif query.limit_per not in GRAINS:
                    raise QueryError("The limit must apply inside one of the groups.")
            name = f"g{index}" if index else "bucket"
            ctes.append(
                f"ranked AS (SELECT *, row_number() OVER (PARTITION BY {name} ORDER BY {order})"
                f" AS place FROM complete{clause})"
            )
            tail = f"FROM ranked WHERE place <= {query.limit} ORDER BY {name}, place"
        else:
            limit = f" LIMIT {query.limit}" if query.limit else ""
            tail = f"FROM complete{clause} ORDER BY {order}{limit}"
        listed = ", ".join(quote(c.name) for c in columns)
        sql = f"WITH {', '.join(ctes)} SELECT {listed} {tail}"
        return Compiled(sql, self.params, columns, self.notes, period, previous)

    def _order(self, query: SemanticQuery, first: ResultColumn) -> str:
        groups = [f"g{i}" for i in range(1, len(query.group_by) + 1)]
        sort = query.sort or ("time" if query.grain else "metric_desc")
        ties = ", ".join([*(["bucket"] if query.grain else []), *groups])
        if sort == "time" and query.grain:
            return ", ".join(["bucket", *groups])
        if sort == "group" and groups:
            return ", ".join(groups)
        name = first.name
        if sort.startswith("change") and query.compare != "none":
            name = f"{first.name}_change"
        direction = "ASC" if sort.endswith("asc") else "DESC"
        return ", ".join(filter(None, [f"{name} {direction} NULLS LAST", ties]))

    def _group_column(self, ref: str, index: int) -> ResultColumn:
        table, column = self._lookup(ref)
        via = ref.partition("@")[2]
        text = table.entity if column.name == table.label_column else label(column.name)
        generic = {"name", "title", "city", "country", "state", "region", "code", "type", "status"}
        if text in generic and column.name != table.label_column:
            same = sum(1 for t in self.model.tables if t.column(column.name))
            text = f"{table.entity} {text}" if same > 1 else text
        if via:
            text += f" ({_step_words(via)})"
        return ResultColumn(f"g{index}", text, "group")

    # Units, periods

    def _split_index(self, query: SemanticQuery) -> int | None:
        for ref in query.metrics:
            metric = self.model.metric(ref.name)
            if metric and metric.split_by in query.group_by:
                return query.group_by.index(metric.split_by) + 1
        return None

    def _keep_units_apart(self, query: SemanticQuery) -> SemanticQuery:
        """Never add dollars to rupees: split by currency unless the question picks one."""
        for ref in query.metrics:
            metric = self.model.metric(ref.name)
            split = metric.split_by if metric else None
            fixed = any(
                f.field == split and f.op == "=" and len(f.values) == 1 for f in query.filters
            )
            if split and split not in query.group_by and not fixed and ref.agg != "count_distinct":
                name = label(split.partition(".")[2])
                self._note(f"Shown per {name}, because different values can't be added together.")
                query = query.model_copy(update={"group_by": [split, *query.group_by]})
        return query

    def _periods(
        self, query: SemanticQuery, leaves: list[Leaf]
    ) -> tuple[Period | None, Period | None]:
        period = query.period
        first, last = self._data_range(query, leaves)
        if (
            period and first and last
            and ((period.start and period.start > last) or (period.end and period.end < first))
        ):  # fmt: skip
            raise QueryError(
                f"The data covers {first.isoformat()} to {last.isoformat()}, which doesn't"
                " include that period."
            )
        if query.compare == "none":
            return period, None
        if query.compare == "custom":
            if not query.compare_period or not period:
                raise QueryError("Comparing needs two periods.")
            return period, query.compare_period
        if query.grain and period is None:
            return None, None
        if period is None:
            raise QueryError("Which period should be compared? For example, 2024 with 2023.")
        before = previous_period(period, query.compare)
        if query.grain:
            # Each bucket is compared with an earlier one, so the first needs earlier data.
            if query.compare == "previous_period" and period.start:
                step = {"day": 1, "week": 7}.get(query.grain)
                months = {"month": 1, "quarter": 3, "year": 12}.get(query.grain, 0)
                back = timedelta(days=step or 0)
                before = Period(start=add_months(period.start, -months) - back, end=period.end)
            return period, before
        if last and period.start and period.end and period.start <= last < period.end:
            days = (last - period.start).days
            assert before.start is not None
            before = Period(start=before.start, end=before.start + timedelta(days=days))
            period = Period(start=period.start, end=last)
            self._note(
                f"The data ends on {last.isoformat()}, so both periods are cut at the same day."
            )
        return period, before

    def _data_range(
        self, query: SemanticQuery, leaves: list[Leaf]
    ) -> tuple[date | None, date | None]:
        if not (query.period or query.grain) or not leaves:
            return None, None
        _, column = self._lookup(self._time(leaves[0].base, query))
        return column.first, column.last

    # Lists

    def _without(self, query: SemanticQuery) -> Compiled:
        table = self.model.table(query.entity or "")
        other = self.model.table(query.other or "")
        if table is None or other is None or len(table.key) != 1:
            raise QueryError("That comparison needs two linked tables.")
        path = find_path(self.model, other.name, table.name)
        scope = _Scope(self.model, other.name)
        key = f"{scope.alias(path)}.{quote(table.key[0])}"
        inner = [f"{key} IS NOT NULL"]
        own = _Scope(self.model, table.name)
        outer: list[str] = []
        for item in query.filters:
            if reachable(self.model, table.name, item.field):
                outer.append(self._condition(item, own.column(item.field)))
            else:
                inner.append(self._condition(item, scope.column(item.field)))
        if query.period:
            ref = self._time(other.name, query)
            self._note(f"Dates are by {label(self._lookup(ref)[1].name)}.")
            if query.period.start:
                inner.append(f"{scope.column(ref)} >= {self._param(query.period.start)}")
            if query.period.end:
                end = query.period.end + timedelta(days=1)
                inner.append(f"{scope.column(ref)} < {self._param(end)}")
        shown = [table.key[0]] if not table.label_column else [table.label_column, table.key[0]]
        outer.append(
            f"t.{quote(table.key[0])} NOT IN"
            f" (SELECT {key} {scope.sql()} WHERE {' AND '.join(inner)})"
        )
        if query.count_groups:
            select, order = "count(*) AS n", ""
            columns = [ResultColumn("n", f"number of {table.entities}", "metric")]
        else:
            select = ", ".join(f"t.{quote(c)} AS c{i}" for i, c in enumerate(shown, 1))
            order = f" ORDER BY 1 LIMIT {query.limit or 1000}"
            columns = [ResultColumn(f"c{i}", label(c), "group") for i, c in enumerate(shown, 1)]
        sql = f"SELECT {select} {own.sql()} WHERE {' AND '.join(outer)}{order}"
        return Compiled(sql, self.params, columns, self.notes, query.period)

    def _rows(self, query: SemanticQuery) -> Compiled:
        table = self.model.table(query.entity or "")
        if table is None:
            raise QueryError("Which records should be listed?")
        scope = _Scope(self.model, table.name)
        shown = list(query.group_by)
        if not shown:
            keep = [c for c in table.columns if c.role not in {Role.KEY, Role.FOREIGN_KEY}]
            names = [*table.key, *([table.label_column] if table.label_column else [])]
            names += [c.name for c in keep]
            shown = [f"{table.name}.{n}" for n in dict.fromkeys(names)][:8]
        where = [self._condition(f, scope.column(f.field)) for f in query.filters]
        if query.period:
            time = scope.column(self._time(table.name, query))
            if query.period.start:
                where.append(f"{time} >= {self._param(query.period.start)}")
            if query.period.end:
                where.append(f"{time} < {self._param(query.period.end + timedelta(days=1))}")
        select = ", ".join(f"{scope.column(ref)} AS c{i}" for i, ref in enumerate(shown, 1))
        order = "1"
        if query.metrics:
            metric = self._metric(query.metrics[0].name)
            if metric.table == table.name and metric.agg not in {"count", "ratio", "difference"}:
                direction = "ASC" if query.sort == "metric_asc" else "DESC"
                order = f"{self._row_value(metric, scope)} {direction} NULLS LAST"
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        sql = f"SELECT {select} {scope.sql()}{clause} ORDER BY {order} LIMIT {query.limit or 50}"
        columns = []
        for i, ref in enumerate(shown, 1):
            metric_info = self.model.metric(ref)
            unit = metric_info.unit if metric_info else ""
            columns.append(ResultColumn(f"c{i}", label(self._lookup(ref)[1].name), "group", unit))
        return Compiled(sql, self.params, columns, self.notes, query.period)


def plural_label(metric: Metric) -> str:
    return plural(metric.label)


def metric_label(metric: Metric, agg: str) -> str:
    if agg == "count_distinct":
        return f"number of {plural_label(metric)}"
    words = {"avg": "average", "min": "lowest", "max": "highest", "median": "median"}
    if agg in words and not metric.label.startswith("average") and metric.unit != "share":
        return f"{words[agg]} {metric.label}"
    return metric.label
