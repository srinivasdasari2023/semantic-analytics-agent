from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from semantic_agent.compiler import QueryError
from semantic_agent.engine import Engine
from semantic_agent.model import Additivity, Role, SemanticModel

Make = Callable[[dict[str, str]], Engine]


def links(engine: Engine) -> set[tuple[str, str, str]]:
    return {(r.table, r.column, r.parent) for r in engine.model.relationships if r.active}


def test_shop_model(shop: Engine) -> None:
    model = shop.model
    assert links(shop) == {
        ("orders", "customer_id", "customers"),
        ("order_lines", "order_id", "orders"),
        ("order_lines", "product_id", "products"),
    }
    lines = model.table("order_lines")
    assert lines and set(lines.key) == {"order_id", "product_id"}
    assert lines.default_time == "orders.order_date"
    assert model.primary_metric == "order_lines.revenue"
    price = model.metric("order_lines.unit_price")
    assert price and price.agg == "avg" and price.additivity is Additivity.NONE
    assert {"revenue", "cost", "gross profit", "gross margin"} <= {m.label for m in model.metrics}


def test_equal_numbers_alone_do_not_make_a_link(make: Make) -> None:
    rows = "\n".join(f"{i},P{i}" for i in range(1, 31))
    people = "\n".join(f"{i},N{i},{20 + i % 10}" for i in range(1, 31))
    engine = make(
        {
            "products.csv": f"product_id,name\n{rows}\n",
            "people.csv": f"person_id,name,age\n{people}\n",
        }
    )
    assert links(engine) == set()


def test_flat_file_with_repeated_order_amounts_is_split(make: Make) -> None:
    """Order freight repeated on each line would be added up several times."""
    rows = []
    for order in range(1, 61):
        for line in range(1, 4):
            rows.append(f"{order},C{order % 7},{10 + order % 13},{line},SKU{line},{line * 2},5")
    text = "order_id,customer,freight,line_no,sku,quantity,unit_price\n" + "\n".join(rows)
    engine = make({"sales.csv": text + "\n"})
    freight = next(m for m in engine.model.metrics if m.label == "freight")
    total = engine.con.execute(f"SELECT sum(freight) FROM {freight.table}").fetchone()
    assert total == (sum(10 + order % 13 for order in range(1, 61)),)


def test_mixed_currencies_are_kept_apart(make: Make) -> None:
    from conftest import agent_for

    rows = "\n".join(f"{i},{'USD' if i % 2 else 'INR'},100" for i in range(1, 21))
    engine = make({"payments.csv": f"payment_id,currency,amount\n{rows}\n"})
    metric = engine.model.metric("payments.amount")
    assert metric and metric.split_by == "payments.currency"
    reply = agent_for(engine).ask("total amount")
    assert len(reply.rows) == 2 and "currency" in " ".join([reply.text, *reply.notes]).lower()


def test_a_total_that_equals_the_formula_is_confirmed(make: Make) -> None:
    rows = "\n".join(
        f"{i},{i % 5 + 1},{i % 3 + 2},{(i % 5 + 1) * (i % 3 + 2)}" for i in range(1, 40)
    )
    engine = make({"sales.csv": f"sale_id,quantity,unit_price,amount\n{rows}\n"})
    amount = engine.model.metric("sales.amount")
    assert amount and amount.confidence == 1 and "checked on the data" in amount.reason


def test_demo_model(demo: Engine) -> None:
    assert len(links(demo)) == 10
    stock = demo.model.table("stock_snapshots")
    assert stock and stock.snapshot_date == "snapshot_date"
    metric = demo.model.metric("stock_snapshots.units_on_hand")
    assert metric and metric.additivity is Additivity.SNAPSHOT


def test_phone_numbers_and_ids_are_not_measures(make: Make) -> None:
    engine = make(
        {"people.csv": "id,name,phone,zip\n1,Ann,5550101234,10001\n2,Bo,5550105678,20002\n"}
    )
    table = engine.model.table("people")
    assert table and not [c.name for c in table.columns if c.role is Role.MEASURE]


def test_model_can_be_edited_and_used_again(shop: Engine, tmp_path: Path) -> None:
    from conftest import SHOP, write

    path = tmp_path / "model.yaml"
    path.write_text(shop.model.to_yaml(), encoding="utf-8")
    folder = write(tmp_path / "data", SHOP)
    assert Engine.from_files([folder], path).model == shop.model

    path.write_text(shop.model.to_yaml().replace("name: freight", "name: gone"), encoding="utf-8")
    with pytest.raises(QueryError):
        Engine.from_files([folder], path)


def test_diagram_lists_every_table(shop: Engine) -> None:
    text = shop.model.to_mermaid()
    assert text.startswith("erDiagram") and "customers ||--o{ orders" in text


def test_one_to_one_table_can_be_followed_backwards() -> None:
    model = SemanticModel.model_validate(
        {
            "tables": [
                {"name": n, "source": n, "entity": n, "rows": 1, "key": [k]}
                for n, k in (("film", "id"), ("film_category", "film_id"), ("category", "id"))
            ],
            "relationships": [
                {
                    "table": "film_category", "column": c, "parent": p, "parent_column": "id",
                    "coverage": 1, "confidence": 1, "evidence": "",
                }
                for c, p in (("film_id", "film"), ("category_id", "category"))
            ],
        }
    )  # fmt: skip
    assert [r.parent for r in model.paths("film", "category")[0]] == ["film_category", "category"]
    assert model.paths("category", "film") == []
