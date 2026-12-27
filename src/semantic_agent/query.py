"""The question in a form that can be checked: metrics, groups, filters and periods, never SQL."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Grain = Literal["day", "week", "month", "quarter", "year"]
Agg = Literal["default", "sum", "avg", "min", "max", "median", "count_distinct"]


class QueryPart(BaseModel):
    # The second setting lists every property as required in the schema that Claude fills in.
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class MetricRef(QueryPart):
    name: str = Field(description="A metric name, or a table.column for min, max or count_distinct")
    agg: Agg = "default"


Sort = Literal["metric_desc", "metric_asc", "change_desc", "change_asc", "time", "group"]


class Filter(QueryPart):
    field: str = Field(description="table.column")
    op: Literal["=", "!=", ">", ">=", "<", "<=", "contains", "is_missing"] = "="
    values: list[str] = Field(description="Any of these values. Numbers and ISO dates as text")


class Having(QueryPart):
    metric: str = Field(description="Name of one of the query's metrics")
    op: Literal["=", "!=", ">", ">=", "<", "<="]
    value: float


class Period(QueryPart):
    start: date | None = Field(description="First day, or null for no lower limit")
    end: date | None = Field(description="Last day, included, or null for no upper limit")


class SemanticQuery(QueryPart):
    kind: Literal["summary", "drivers", "without", "rows"] = Field(
        "summary",
        description="summary: metrics by group. drivers: which groups explain a change."
        " without: members of an entity with no rows in another table. rows: list records.",
    )
    metrics: list[MetricRef] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list, description="table.column to group by")
    grain: Grain | None = Field(None, description="Set to get one row per day, week, month...")
    time_field: str | None = Field(None, description="table.column, only if not the default date")
    period: Period | None = None
    filters: list[Filter] = Field(default_factory=list)
    having: list[Having] = Field(default_factory=list)
    compare: Literal["none", "previous_period", "previous_year", "custom"] = "none"
    compare_period: Period | None = Field(None, description="Only for compare = custom")
    share: bool = Field(False, description="Add each group's share of the total")
    show_only: list[Filter] = Field(
        default_factory=list,
        description="Rows to show after shares are calculated; field must be in group_by",
    )
    running_total: bool = False
    average_over: str | None = Field(
        None,
        description="Average of the metric's total per day, week, month, quarter, year, or per"
        " table name: 'month' gives average monthly revenue, 'orders' average order value",
    )
    sort: Sort | None = None
    limit: int | None = Field(None, ge=1, le=1000)
    limit_per: str | None = Field(None, description="Apply limit inside each value of this group")
    count_groups: bool = Field(False, description="Return how many groups remain, not the groups")
    entity: str | None = Field(None, description="Table name, for without and rows")
    other: str | None = Field(None, description="For without: the table that has no matching rows")


def described(period: Period | None) -> str:
    """The period in words, as short as it can be said."""
    if period is None or (period.start is None and period.end is None):
        return "all dates"
    start, end = period.start, period.end
    if start is None:
        return f"up to {_day(end)}"
    if end is None:
        return f"from {_day(start)}"
    next_day = date.fromordinal(end.toordinal() + 1)
    months = (next_day.year - start.year) * 12 + next_day.month - start.month
    if start.day == 1 and next_day.day == 1:
        if months == 12 and start.month == 1:
            return str(start.year)
        if months == 1:
            return start.strftime("%B %Y")
        if months == 3 and start.month % 3 == 1:
            return f"Q{start.month // 3 + 1} {start.year}"
        if months % 12 == 0 and start.month == 1:
            return f"{start.year} to {end.year}"
        return f"{start.strftime('%B %Y')} to {end.strftime('%B %Y')}"
    return _day(start) if start == end else f"{_day(start)} to {_day(end)}"


def during(period: Period | None) -> str:
    """The period with the preposition it needs: "in 2024", "on 3 May 2024"."""
    words = described(period)
    if period is None or words.startswith(("from", "up to", "all")):
        return words
    if period.start == period.end:
        return f"on {words}"
    return f"from {words}" if " to " in words else f"in {words}"


def _day(value: date | None) -> str:
    return f"{value.day} {value.strftime('%B %Y')}" if value else ""
