"""Questions on a tiny shop whose figures can be checked by hand."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from semantic_agent.agent import Agent, Conversation, Reply
from semantic_agent.compiler import Compiler, QueryError
from semantic_agent.engine import Engine
from semantic_agent.planning import Plan
from semantic_agent.query import Filter, Having, MetricRef, Period, SemanticQuery

Ask = Callable[[str], Reply]

# Revenue per order: 100 = 180, 101 = 50, 102 = 320, 103 = 220. Total 770.


@pytest.mark.parametrize(
    ("question", "rows"),
    [
        ("total revenue", [[770]]),
        ("what is the freight in 2024?", [[60]]),
        ("revenue by category", [["Water", 400], ["Air", 370]]),
        ("sales in India", [[230]]),
        ("sales excluding India", [[540]]),
        ("how many orders", [[4]]),
        ("how many customers have more than 1 order", [[2]]),
        ("customers without orders", [["Cy Park", 3]]),
        ("top product by quantity", [["Valve", 10]]),
        ("average order value", [[192.5]]),
        ("average unit price", [[pytest.approx(323 / 6)]]),
        ("number of orders by category", [["Air", 3], ["Water", 2]]),
        ("revenue by year", [["2024-01-01", 550], ["2025-01-01", 220]]),
        ("cost of Fan", [[210]]),
        ("gross profit by category", [["Air", 160], ["Water", 150]]),
        ("cancelled orders", [[1]]),
        ("orders with freight over 15", None),
        ("most expensive product", [["Pump", 80]]),
        ("lowest revenue product", [["Valve", 80]]),
    ],
)
def test_figures(ask: Ask, question: str, rows: list[list[Any]] | None) -> None:
    reply = ask(question)
    assert reply.kind == "answer", reply.text
    if rows is None:
        assert len(reply.rows) == 3
    else:
        assert reply.rows == rows
    assert reply.sql.lstrip().upper().startswith(("SELECT", "WITH"))


@pytest.mark.parametrize(
    ("question", "words"),
    [
        ("freight by category", "counted more than once"),
        ("sum of unit price", "Adding up unit price has no meaning"),
        ("revenue in Atlantis", "atlantis"),
        ("revenue in 1999", "The data covers"),
        ("employee turnover", "employee"),
    ],
)
def test_it_refuses_instead_of_guessing(ask: Ask, question: str, words: str) -> None:
    reply = ask(question)
    assert reply.kind == "clarify"
    assert words in reply.text
    assert not reply.rows


def test_comparison_share_and_running_total(ask: Ask) -> None:
    assert "down 60.0% from 550" in ask("revenue in 2025 compared to 2024").text
    running = ask("cumulative revenue by month in 2024")
    assert running.rows[-1][-1] == 550


def test_shares_add_up(ask: Ask) -> None:
    reply = ask("revenue share by category")
    assert sum(r[2] for r in reply.rows) == pytest.approx(1)


def test_follow_up_questions(ask: Ask) -> None:
    ask("revenue by category in 2024")
    reply = ask("what about 2025")
    assert reply.rows == [["Air", 220]]
    assert ask("only India").kind in {"answer", "clarify"}


def test_drivers_name_the_group_behind_a_change(ask_demo: Ask) -> None:
    reply = ask_demo("why did revenue fall in September 2025?")
    assert "West" in reply.text and "not what caused it" in " ".join(reply.notes)
    assert reply.chart == "bar"


def test_two_paths_lead_to_a_choice(ask_demo: Ask) -> None:
    reply = ask_demo("revenue by region")
    assert reply.kind == "clarify" and reply.options == ["by customer", "by sales rep"]
    chosen = ask_demo("by customer")
    assert chosen.kind == "answer" and chosen.planner == "choice" and len(chosen.rows) == 4


def test_stock_is_taken_at_the_end_of_each_period(ask_demo: Ask, demo: Engine) -> None:
    reply = ask_demo("units on hand by month in 2025")
    last = demo.con.execute(
        "SELECT sum(units_on_hand) FROM stock_snapshots"
        " WHERE snapshot_date = (SELECT max(snapshot_date) FROM stock_snapshots)"
    ).fetchone()
    assert last and reply.rows[-1][1] == last[0]


def test_what_is_in_the_data(ask: Ask) -> None:
    reply = ask("what data do you have?")
    assert reply.kind == "about" and "customers (3)" in reply.text and reply.options
    assert ask("hello").kind == "about"


def test_typing_mistakes_are_repaired_and_noted(ask: Ask) -> None:
    reply = ask("revnue by catgory")
    assert reply.rows == [["Water", 400], ["Air", 370]]
    assert any("catgory" in n for n in reply.notes)


def test_similar_words_are_not_mistakes(ask: Ask) -> None:
    assert ask("marketing spend").kind == "clarify"


def compiled(engine: Engine, **parts: Any) -> list[tuple[Any, ...]]:
    return engine.run(SemanticQuery(**parts)).rows


def test_queries_from_code(shop: Engine) -> None:
    revenue = [MetricRef(name="order_lines.revenue")]
    rows = compiled(
        shop,
        metrics=revenue,
        group_by=["customers.name"],
        having=[Having(metric="order_lines.revenue", op=">", value=300)],
    )
    assert rows == [("Bo Chen", 540)]
    rows = compiled(
        shop,
        metrics=revenue,
        average_over="month",
        period=Period(start="2024-01-01", end="2024-12-31"),
    )
    assert rows == [(275,)]
    rows = compiled(
        shop,
        kind="rows",
        entity="orders",
        filters=[Filter(field="orders.status", op="contains", values=["cancel"])],
    )
    assert len(rows) == 1


@pytest.mark.parametrize(
    "parts",
    [
        {"metrics": []},
        {"metrics": [MetricRef(name="nothing.here")]},
        {"metrics": [MetricRef(name="orders.count")], "group_by": ["orders.nothing"]},
        {"metrics": [MetricRef(name="orders.freight")], "group_by": ["products.category"]},
        {"kind": "rows", "entity": "nothing"},
        {"kind": "without", "entity": "customers", "other": "products"},
        {
            "metrics": [MetricRef(name="orders.count")],
            "filters": [Filter(field="orders.freight", op=">", values=["1; DROP TABLE orders"])],
        },
    ],
)
def test_impossible_queries_are_refused(shop: Engine, parts: dict[str, Any]) -> None:
    with pytest.raises(QueryError):
        Compiler(shop.model).compile(SemanticQuery(**parts))


def test_values_are_bound_not_pasted_into_sql(shop: Engine) -> None:
    hostile = "x' OR 1=1 --"
    result = shop.run(
        SemanticQuery(
            metrics=[MetricRef(name="orders.count")],
            filters=[Filter(field="orders.status", values=[hostile])],
        )
    )
    assert hostile not in result.sql and hostile in result.params.values()
    assert result.rows == [(0,)]


def test_a_failing_query_becomes_a_question(shop: Engine) -> None:
    class Broken:
        name = "broken"

        def plan(self, question: str, history: list[Any]) -> Plan:
            return Plan("query", query=SemanticQuery(metrics=[MetricRef(name="no.metric")]))

    reply = Agent(shop, Broken()).ask("anything", Conversation())
    assert reply.kind == "clarify" and reply.options


@pytest.mark.parametrize(
    ("question", "words"),
    [
        ("compare 2025 and 2024 revenue by category", "from"),
        ("average stock of Glacier 80 in 2025", "Average units on hand"),
        ("fastest growing products", "changed most upwards"),
        ("products with the biggest drop in revenue", "changed most downwards"),
        ("which product grew the most", "rose most"),
        ("month over month revenue growth in 2025", "Compared with the month before"),
        ("revenue vs last year", "up"),
        ("which customers have never ordered", "Indigo Hospital"),
        ("top 3 products in each category", "highest single figure"),
        ("gross margin by category", "%"),
        ("gross margin in 2025 vs 2024", "percentage points"),
        ("highest list price", "Highest list price"),
        ("lowest freight", "Lowest freight"),
        ("how many customers have more than 40 orders", "with more than 40 orders"),
        ("revenue by category and quarter in 2025", "Q"),
        ("orders per week in 2025", "the week of"),
        ("daily orders in the last 7 days", "December 2025"),
        ("orders where delivered date is missing", ""),
        ("what percentage of revenue comes from Chillers", "of all revenue"),
        ("list products", "products"),
        ("average revenue per customer", "per customer"),
        ("who bought the most", "revenue"),
        ("revenue in the first half of 2025", "2025"),
        ("revenue over the last 3 months", "2025"),
        ("revenue in FY 2025", "financial year"),
        ("only cancelled orders by month", "2025"),
        ("number of distinct segments", "segments"),
        ("revenue for Hospital and Laboratory", "Hospital"),
        ("why did gross profit rise in May 2025", "came mostly from"),
    ],
)
def test_wording(ask_demo: Ask, question: str, words: str) -> None:
    reply = ask_demo(question)
    assert words in reply.text, reply.text


def test_more_queries_from_code(demo: Engine) -> None:
    """Combinations that the rules rarely produce but Claude may."""
    revenue = [MetricRef(name="order_lines.revenue")]
    both = compiled(
        demo,
        metrics=[*revenue, MetricRef(name="orders.freight")],
        group_by=["customers.segment"],
        period=Period(start="2025-01-01", end="2025-12-31"),
        compare="previous_year",
        sort="group",
    )
    assert [r[0] for r in both] == sorted(r[0] for r in both) and len(both) == 4
    shown = compiled(
        demo,
        metrics=revenue,
        group_by=["products.category"],
        share=True,
        show_only=[Filter(field="products.category", values=["Chillers"])],
    )
    assert len(shown) == 1 and 0 < shown[0][2] < 1
    per_month = compiled(
        demo, metrics=revenue, group_by=["products.category"], grain="month", limit=1,
        limit_per="month",
    )  # fmt: skip
    assert len(per_month) == 24
    counted = compiled(
        demo,
        metrics=revenue,
        group_by=["customers.customer_name"],
        having=[Having(metric="order_lines.revenue", op=">", value=0)],
        count_groups=True,
    )
    assert counted == [(58,)]
    dated = compiled(
        demo,
        metrics=[MetricRef(name="orders.count")],
        filters=[Filter(field="orders.order_date", op=">=", values=["2025-12-01"])],
    )
    assert 0 < dated[0][0] < 300
    extremes = compiled(
        demo,
        metrics=[MetricRef(name="products.list_price", agg=a) for a in ("min", "max", "median")],
    )[0]
    assert extremes[0] < extremes[2] < extremes[1]
    without = compiled(
        demo,
        kind="without",
        entity="customers",
        other="orders",
        period=Period(start="2025-12-01", end="2025-12-31"),
        filters=[Filter(field="customers.segment", values=["Hospital"])],
        count_groups=True,
    )
    assert without[0][0] >= 1


@pytest.mark.parametrize(
    "parts",
    [
        {"limit": 1, "limit_per": "customers.segment", "group_by": ["products.category"]},
        {"compare": "previous_period"},
        {"compare": "custom", "period": Period(start="2025-01-01", end="2025-12-31")},
        {"average_over": "nothing"},
        {"having": [Having(metric="orders.count", op=">", value=1)]},
        {"time_field": "orders.status", "grain": "month"},
        {"filters": [Filter(field="orders.order_date", values=["soon"])]},
    ],
)
def test_incomplete_queries_are_refused(demo: Engine, parts: dict[str, Any]) -> None:
    with pytest.raises(QueryError):
        demo.run(SemanticQuery(metrics=[MetricRef(name="order_lines.revenue")], **parts))


def test_plural_of_a_group_reached_by_one_path(ask_demo: Ask) -> None:
    ask_demo("revenue by region")
    assert "4 regions (by customer) in all" in ask_demo("by customer").text
