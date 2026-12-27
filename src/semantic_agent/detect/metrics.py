"""Build the list of metrics, including ones that no column holds, such as revenue."""

from __future__ import annotations

from collections.abc import Set

import duckdb

from ..model import Additivity, Column, Factor, Metric, Role, SemanticModel, Table
from ..text import label, quote, tokens
from .roles import additivity_of
from .words import (
    ADDITIVE,
    METRIC_SYNONYMS,
    MONEY,
    NOT_ADDITIVE,
    NOT_REVENUE,
    QUANTITY,
    REVENUE,
    REVENUE_LIKE,
    SNAPSHOT,
    SPLIT_ALL,
    SPLIT_MONEY,
    SPLIT_QUANTITY,
)


def build_metrics(con: duckdb.DuckDBPyConnection, model: SemanticModel) -> None:
    for table in model.tables:
        columns = [_column_metric(model, table, c) for c in table.columns if c.role is Role.MEASURE]
        model.metrics += columns
        _derive(con, model, table, columns)
        model.metrics.append(
            Metric(
                name=f"{table.name}.count",
                label=f"number of {table.entities}",
                table=table.name,
                agg="count",
                reason="counts rows",
                synonyms=[table.entities, f"{table.entity} count", f"count of {table.entities}"],
            )
        )
        model.metrics += [
            _flag_rate(con, table, c) for c in table.columns if _is_flag(con, table, c)
        ]
        _name_main_amount(model, table, columns)
    _choose_primary(model)
    for metric in model.metrics:
        known = METRIC_SYNONYMS.get(metric.label, [])
        metric.synonyms = list(dict.fromkeys([*metric.synonyms, *known]))


DURATION = ("length", "duration")
TIME_UNITS = {"millisecond", "second", "minute", "hour"}
MONEY_ENTITIES = {"payment", "expense", "refund", "donation", "sale", "fee", "charge"}


def _name_main_amount(model: SemanticModel, table: Table, columns: list[Metric]) -> None:
    """ "Order value" and "total payments" mean the main amount of an order or a payment."""
    amounts = [
        m for m in columns
        if m.unit == "money" and m.additivity is Additivity.FULL
        and set(tokens(m.label)) & REVENUE_LIKE and not set(tokens(m.label)) & NOT_REVENUE
    ]  # fmt: skip
    amounts.sort(key=lambda m: "subtotal" in tokens(m.label))
    if amounts:
        names = [f"{table.entity} {word}" for word in ("value", "amount", "total")]
        if len(amounts) == 1 and tokens(table.entity)[-1] in MONEY_ENTITIES:
            names.append(table.entities)
        amounts[0].synonyms += names


def _is_flag(con: duckdb.DuckDBPyConnection, table: Table, column: Column) -> bool:
    if column.role is not Role.DIMENSION:
        return False
    return column.type == "boolean" or (
        column.type == "integer" and column.distinct == 2 and set(column.values) == {"0", "1"}
    )


def _flag_rate(con: duckdb.DuckDBPyConnection, table: Table, column: Column) -> Metric:
    words = label(column.name).removeprefix("is ").removeprefix("has ").removesuffix(" flag")
    return Metric(
        name=f"{table.name}.{column.name}_rate",
        label=f"{words} rate",
        table=table.name,
        agg="avg",
        column=f"{table.name}.{column.name}",
        additivity=Additivity.NONE,
        unit="share",
        reason="share of rows where the flag is set",
        synonyms=[f"share {words}", f"percent {words}", f"percentage {words}"],
    )


def _unit(table: Table, column: Column, words: set[str], kind: Additivity) -> str:
    if words & {"percent", "percentage"}:
        return "percent"
    if words & {"margin", "discount"} and kind is Additivity.NONE:
        return "share" if column.type == "number" else "percent"
    if words & (MONEY - {"value"}) or words - {*tokens(table.entity)} == {"total"}:
        return "money"
    return ""


def _column_metric(model: SemanticModel, table: Table, column: Column) -> Metric:
    words = set(tokens(column.name))
    kind = additivity_of(table, column)
    known = bool(words & (ADDITIVE | NOT_ADDITIVE | SNAPSHOT | {"discount", "margin"}))
    if kind is Additivity.SNAPSHOT and table.snapshot_date:
        reason = f"a level at a date: taken from the last {table.snapshot_date} in each period"
    elif kind is Additivity.SNAPSHOT:
        kind, reason = Additivity.FULL, "a level without a date, so it may be added up"
    elif kind is Additivity.NONE:
        reason = "a price, rate or reading: averaged, never added up"
    else:
        reason = "an amount: added up" if known else "an unknown number: assumed to be an amount"
    name = label(column.name)
    if words == {"total"}:
        name = f"{table.entity} total"
    unit = _unit(table, column, words, kind)
    return Metric(
        name=f"{table.name}.{column.name}",
        label=name,
        table=table.name,
        agg="avg" if kind is Additivity.NONE else "sum",
        column=f"{table.name}.{column.name}",
        additivity=kind,
        unit=unit,
        split_by=_split_by(model, table, unit),
        confidence=0.9 if known else 0.5,
        reason=reason,
        synonyms=[
            *([f"{table.entity} {name}"] if table.entity not in name else []),
            *(["stock", "inventory", "stock level"] if words & {"hand", "stock"} else []),
            *(
                [f"{prefix}{word}" for prefix in ("", f"{table.entity} ") for word in DURATION]
                if words <= TIME_UNITS
                else []
            ),
        ],
    )


def _split_by(model: SemanticModel, table: Table, unit: str) -> str | None:
    """A column whose values must not be mixed in one total, such as the currency."""
    for other in model.tables:
        paths = model.paths(table.name, other.name)
        if not paths or len(paths[0]) > 2:
            continue
        for column in other.columns:
            if column.role is not Role.DIMENSION or column.distinct < 2:
                continue
            words = set(tokens(column.name))
            same_table = other.name == table.name
            if (
                (words & SPLIT_MONEY and unit == "money")
                or (words & SPLIT_QUANTITY and unit != "money" and same_table)
                or (words & SPLIT_ALL and same_table)
            ):
                return f"{other.name}.{column.name}"
    return None


# --- Metrics that are calculated from several columns -----------------------------------------


def _pick(
    columns: list[Metric], wanted: set[str], unwanted: Set[str] = frozenset()
) -> Metric | None:
    for metric in columns:
        words = set(tokens(metric.name.partition(".")[2]))
        if words & wanted and not words & unwanted:
            return metric
    return None


def _discount(table: Table, con: duckdb.DuckDBPyConnection) -> Factor | None:
    for column in table.columns:
        words = set(tokens(column.name))
        if "discount" not in words or "amount" in words or column.role is not Role.MEASURE:
            continue
        row = con.execute(
            f"SELECT min({quote(column.name)}), max({quote(column.name)}) FROM {quote(table.name)}"
        ).fetchone()
        if not row or row[0] is None or row[0] < 0:
            return None
        if row[1] <= 1:
            return Factor(column=f"{table.name}.{column.name}", one_minus=1)
        if row[1] <= 100 and "percent" in words:
            return Factor(column=f"{table.name}.{column.name}", one_minus=100)
    return None


def _derive(
    con: duckdb.DuckDBPyConnection, model: SemanticModel, table: Table, columns: list[Metric]
) -> None:
    quantity = _pick(
        [c for c in columns if c.additivity is Additivity.FULL],
        QUANTITY,
        MONEY | {"stock", "on", "reorder"},
    )
    price = _pick([c for c in columns if c.additivity is Additivity.NONE], {"price"})
    total = _pick(
        [c for c in columns if c.additivity is Additivity.FULL and c.unit == "money"],
        REVENUE_LIKE,
        NOT_REVENUE,
    )
    buying = bool(set(tokens(table.name)) & {"purchase", "po", "procurement"})
    revenue = total
    if quantity and price and quantity.column and price.column:
        factors = [Factor(column=quantity.column), Factor(column=price.column)]
        discount = _discount(table, con)
        if discount:
            factors.append(discount)
        listed = " × ".join(
            label(f.column.partition(".")[2]) if not f.one_minus else "(1 − discount)"
            for f in factors
        )
        if total is None:
            revenue = Metric(
                name=f"{table.name}.{'purchase_value' if buying else 'revenue'}",
                label="purchase value" if buying else "revenue",
                table=table.name,
                factors=factors,
                unit="money",
                split_by=_split_by(model, table, "money"),
                confidence=0.85,
                reason=f"calculated on each row: {listed}",
            )
            model.metrics.append(revenue)
        elif total.column and _formula_holds(con, table, total.column, factors):
            total.confidence = 1.0
            total.reason = f"an amount: checked on the data, it equals {listed}"
    if not revenue or not quantity or not quantity.column or buying:
        return
    cost = _pick([c for c in columns if c.additivity is Additivity.FULL], {"cost", "cogs"})
    if cost is None:
        cost = _unit_cost(model, table, quantity.column)
        if cost:
            model.metrics.append(cost)
    profit = _pick([c for c in columns if c.additivity is Additivity.FULL], {"profit"})
    if profit is None and cost is not None:
        profit = Metric(
            name=f"{table.name}.gross_profit",
            label="gross profit",
            table=table.name,
            agg="difference",
            parts=[revenue.name, cost.name],
            unit="money",
            split_by=revenue.split_by,
            confidence=min(revenue.confidence, cost.confidence),
            reason=f"{revenue.label} minus {cost.label}",
        )
        model.metrics.append(profit)
    if profit is not None:
        model.metrics.append(
            Metric(
                name=f"{table.name}.gross_margin",
                label="gross margin",
                table=table.name,
                agg="ratio",
                parts=[profit.name, revenue.name],
                additivity=Additivity.NONE,
                unit="share",
                split_by=revenue.split_by,
                confidence=profit.confidence,
                reason=f"total {profit.label} divided by total {revenue.label}",
            )
        )


def _unit_cost(model: SemanticModel, table: Table, quantity: str) -> Metric | None:
    for other in model.tables:
        paths = model.paths(table.name, other.name)
        if len(paths) != 1 or len(paths[0]) > 1:
            continue
        for column in other.columns:
            words = set(tokens(column.name))
            if (
                column.role is Role.MEASURE
                and "cost" in words
                and not words & {"total", "shipping"}
            ):
                if other.name != table.name and additivity_of(other, column) is not Additivity.NONE:
                    continue
                where = f" (the current one in {other.name})" if other.name != table.name else ""
                return Metric(
                    name=f"{table.name}.cost",
                    label="cost",
                    table=table.name,
                    factors=[Factor(column=quantity), Factor(column=f"{other.name}.{column.name}")],
                    unit="money",
                    split_by=_split_by(model, table, "money"),
                    confidence=0.75,
                    reason=f"calculated on each row: quantity × {label(column.name)}{where}",
                )
    return None


def _formula_holds(
    con: duckdb.DuckDBPyConnection, table: Table, total: str, factors: list[Factor]
) -> bool:
    def sql(factor: Factor) -> str:
        column = f"{quote(factor.column.partition('.')[2])}::DOUBLE"
        return f"(1 - {column} / {factor.one_minus})" if factor.one_minus else column

    amount = quote(total.partition(".")[2])
    product = " * ".join(sql(f) for f in factors)
    row = con.execute(
        f"SELECT avg((abs({amount} - {product}) <= 0.011 + 0.001 * abs({amount}))::INT)"
        f" FROM {quote(table.name)} WHERE {amount} IS NOT NULL"
    ).fetchone()
    return bool(row and row[0] is not None and row[0] >= 0.98)


# --- The metric behind "top products" and "how are we doing" ----------------------------------


def _choose_primary(model: SemanticModel) -> None:
    if not model.metrics:
        return
    rows = {t.name: t.rows for t in model.tables}

    def score(metric: Metric) -> tuple[int, int, bool]:
        words = set(tokens(metric.label)) | set(tokens(metric.name.partition(".")[2]))
        planned = (words | set(tokens(metric.table))) & NOT_REVENUE
        if metric.additivity is not Additivity.FULL or metric.agg not in {"sum"}:
            rank = 0
        elif words & REVENUE and not planned:
            rank = 5
        elif metric.unit == "money" and words & REVENUE_LIKE and not planned:
            rank = 4
        elif words & QUANTITY and not planned:
            rank = 3
        elif metric.confidence > 0.5 and not planned:
            rank = 2
        else:
            rank = 1
        return rank, rows[metric.table], "subtotal" not in words

    best = max(model.metrics, key=score)
    model.primary_metric = best.name
    for metric in model.metrics:
        if score(metric)[0] == 4:
            # "Sales by region" should work even when the column is called "amount" or "total".
            metric.synonyms += ["revenue", "sales", "turnover"]
