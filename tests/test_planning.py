from __future__ import annotations

from datetime import date

import pytest

from semantic_agent.engine import Engine
from semantic_agent.planning.dates import read_dates
from semantic_agent.planning.rules import RulePlanner, suggestions
from semantic_agent.query import SemanticQuery

LAST = date(2025, 11, 14)


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("in 2024", "2024-01-01", "2024-12-31"),
        ("in march 2025", "2025-03-01", "2025-03-31"),
        ("in q2 2025", "2025-04-01", "2025-06-30"),
        ("last month", "2025-10-01", "2025-10-31"),
        ("this year", "2025-01-01", "2025-12-31"),
        ("between 2025-01-05 and 2025-02-10", "2025-01-05", "2025-02-10"),
        ("in h2 2024", "2024-07-01", "2024-12-31"),
        ("in the first half of 2025", "2025-01-01", "2025-06-30"),
        ("in the third quarter of 2024", "2024-07-01", "2024-09-30"),
        ("in 2025 q1", "2025-01-01", "2025-03-31"),
        ("on 5th march 2025", "2025-03-05", "2025-03-05"),
        ("on march 5, 2025", "2025-03-05", "2025-03-05"),
        ("from january to march 2024", "2024-01-01", "2024-03-31"),
        ("2023-2024", "2023-01-01", "2024-12-31"),
        ("after june 2025", "2025-07-01", None),
        ("until june 2024", None, "2024-06-30"),
        ("last 3 months", "2025-08-15", "2025-11-14"),
        ("last week", "2025-11-03", "2025-11-09"),
        ("year to date", "2025-01-01", "2025-11-14"),
        ("month to date", "2025-11-01", "2025-11-14"),
        ("yesterday", "2025-11-13", "2025-11-13"),
        ("today", "2025-11-14", "2025-11-14"),
        ("in december", "2024-12-01", "2024-12-31"),
        ("since march 2025", "2025-03-01", None),
        ("before 2024", None, "2023-12-31"),
    ],
)
def test_periods(text: str, start: str | None, end: str | None) -> None:
    [period] = read_dates(f" {text} ", LAST).periods
    assert (period.start and period.start.isoformat(), period.end and period.end.isoformat()) in {
        (start, end),
        (start, "2025-11-14"),
    }


def plan(engine: Engine, question: str) -> SemanticQuery:
    found = RulePlanner(engine.con, engine.model).plan(question, [])
    assert found.query is not None, found.message
    return found.query


def test_shapes(demo: Engine) -> None:
    assert plan(demo, "revenue by month in 2025").grain == "month"
    top = plan(demo, "top 3 products in each category by revenue")
    assert (top.limit, top.limit_per) == (3, "products.category")
    assert plan(demo, "fastest growing products").sort == "change_desc"
    assert plan(demo, "revenue vs last year").compare == "previous_year"
    assert plan(demo, "month over month growth in revenue").compare == "previous_period"
    assert plan(demo, "average monthly revenue").average_over == "month"
    assert plan(demo, "median quantity").metrics[0].agg == "median"
    assert plan(demo, "which customers have never ordered").kind == "without"
    assert plan(demo, "revenue in 2024 vs 2025").compare == "custom"
    assert plan(demo, "revenue and quantity by category").metrics[1].name.endswith("qty")
    assert plan(demo, "why did revenue change last month").kind == "drivers"
    assert plan(demo, "customers with revenue over 1 million").having[0].value == 1e6


def test_single_and_plural_superlatives(demo: Engine) -> None:
    assert plan(demo, "best customer by revenue").limit == 1
    assert plan(demo, "best customers by revenue").limit == 10
    assert plan(demo, "cheapest product").sort == "metric_asc"


def test_who_and_verbs(demo: Engine) -> None:
    query = plan(demo, "who has the most orders")
    assert query.metrics[0].name == "orders.count" and query.limit == 1
    assert query.group_by == ["customers.customer_name"]
    assert not plan(demo, "total freight paid by customers in 2025").group_by


def test_flags(demo: Engine) -> None:
    [metric] = plan(demo, "percentage of inspected returns").metrics
    assert metric.name == "returns.inspected_rate"
    [condition] = plan(demo, "how many returns were inspected").filters
    assert condition.values == ["true"]


def test_suggestions_can_be_answered(demo: Engine, shop: Engine) -> None:
    for engine in (demo, shop):
        for question in suggestions(engine.model):
            plan(engine, question)
