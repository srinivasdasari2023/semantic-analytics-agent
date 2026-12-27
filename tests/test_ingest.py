"""Untidy files must be read as what they mean, and every change must be noted."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import duckdb
import openpyxl
import pytest

from semantic_agent.engine import Engine
from semantic_agent.ingest import IngestError


def one(tmp_path: Path, name: str, text: str | bytes) -> Engine:
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return Engine.from_files([path])


def values(engine: Engine, table: str, column: str) -> list[object]:
    return [r[0] for r in engine.con.execute(f'SELECT "{column}" FROM "{table}"').fetchall()]


def types(engine: Engine, table: str) -> dict[str, str]:
    found = engine.model.table(table)
    assert found
    return {c.name: c.type for c in found.columns}


def test_title_rows_and_totals_are_left_out(tmp_path: Path) -> None:
    engine = one(
        tmp_path,
        "sales.csv",
        "Sales report,,\nPrepared by finance,,\nRegion,Rep,Amount\nNorth,Ann,10\nSouth,Bo,20\n"
        "East,Cy,30\nTotal,,60\n",
    )
    assert sorted(values(engine, "sales", "amount")) == [10, 20, 30]
    assert any("above the header" in n for n in engine.model.notes)
    assert any("total row" in n for n in engine.model.notes)


def test_months_as_columns_become_rows(tmp_path: Path) -> None:
    engine = one(tmp_path, "budget.csv", "Dept,Jan 2025,Feb 2025,Mar 2025\nHR,1,2,3\nIT,4,5,6\n")
    assert engine.con.execute("SELECT count(*) FROM budget").fetchone() == (6,)
    assert date(2025, 2, 1) in values(engine, "budget", "period")


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        (["$1,200.50", "$(30.00)", "$5"], [1200.5, -30, 5]),
        (["₹1,20,000", "₹45,000", "₹99"], [120000, 45000, 99]),
        (["1.200,50", "3.000,75", "12,25"], [1200.5, 3000.75, 12.25]),
        (["12%", "3.5%", "100%"], [12, 3.5, 100]),
    ],
)
def test_written_numbers(tmp_path: Path, cells: list[str], expected: list[float]) -> None:
    rows = "\n".join(f'{i},"{c}"' for i, c in enumerate(cells))
    engine = one(tmp_path, "t.csv", f"id,amount\n{rows}\n")
    found = [float(v) for v in values(engine, "t", "amount")]  # type: ignore[arg-type]
    assert found == pytest.approx(expected)


def test_codes_keep_their_zeros(tmp_path: Path) -> None:
    engine = one(tmp_path, "t.csv", "code,qty\n00417,1\n00418,2\n")
    assert values(engine, "t", "code") == ["00417", "00418"]


def test_day_first_dates_are_recognised_from_all_values(tmp_path: Path) -> None:
    engine = one(tmp_path, "t.csv", "id,order date\n1,03/04/2025\n2,25/04/2025\n")
    assert values(engine, "t", "order_date") == [date(2025, 4, 3), date(2025, 4, 25)]


def test_dates_that_fit_both_ways_are_noted(tmp_path: Path) -> None:
    engine = one(tmp_path, "t.csv", "id,order date\n1,03/04/2025\n2,05/06/2025\n")
    assert any("month" in n or "day" in n for n in engine.model.notes)


def test_values_that_do_not_fit_the_type_are_counted(tmp_path: Path) -> None:
    rows = "\n".join(f"{i},{i * 10}" for i in range(1, 40))
    engine = one(tmp_path, "t.csv", f"id,amount\n{rows}\n40,unknown\n")
    assert types(engine, "t")["amount"] == "integer"
    assert any("amount" in n for n in engine.model.notes)


def test_separator_and_encoding_are_detected(tmp_path: Path) -> None:
    engine = one(tmp_path, "t.csv", "name;city\nJosé;Málaga\nZoë;Köln\n".encode("cp1252"))
    assert values(engine, "t", "city") == ["Málaga", "Köln"]


def test_nested_json_becomes_linked_tables(tmp_path: Path) -> None:
    orders = [
        {
            "id": n,
            "details": {"channel": "web"},
            "lines": [{"sku": "A", "qty": n}, {"sku": "B", "qty": 1}],
        }
        for n in range(1, 6)
    ]
    engine = one(tmp_path, "orders.json", json.dumps(orders))
    assert engine.con.execute("SELECT count(*), sum(qty) FROM lines").fetchone() == (10, 20)
    assert "channel" in types(engine, "orders")
    links = {(r.table, r.column, r.parent) for r in engine.model.relationships if r.active}
    assert ("lines", "order_id", "orders") in links


def test_json_lines(tmp_path: Path) -> None:
    engine = one(tmp_path, "t.jsonl", '{"a": 1, "b": "x"}\n{"a": 2, "b": "y"}\n')
    assert values(engine, "t", "b") == ["x", "y"]


def test_excel_sheets_become_tables(tmp_path: Path) -> None:
    book = openpyxl.Workbook()
    book.active.title = "Staff"  # type: ignore[union-attr]
    for row in (["Name", "Hired"], ["Ann", date(2024, 1, 2)], ["Bo", date(2023, 5, 6)]):
        book.active.append(row)  # type: ignore[union-attr]
    book.create_sheet("Empty")
    book.save(tmp_path / "hr.xlsx")
    engine = Engine.from_files([tmp_path / "hr.xlsx"])
    assert types(engine, "staff") == {"name": "text", "hired": "date"}


def test_databases_and_parquet(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "a.sqlite")) as lite, lite:
        lite.execute("CREATE TABLE cities (id INTEGER, city TEXT)")
        lite.execute("INSERT INTO cities VALUES (1, 'Pune')")
    with duckdb.connect(str(tmp_path / "b.duckdb")) as duck:
        duck.execute("CREATE TABLE towns AS SELECT 1 AS id, 'Hosur' AS town")
        duck.execute(f"COPY towns TO '{tmp_path / 'c.parquet'}'")
    engine = Engine.from_files([tmp_path])
    assert {t.name for t in engine.model.tables} == {"cities", "towns", "c"}


@pytest.mark.parametrize(
    ("name", "content"),
    [("a.pdf", b"x"), ("a.xlsx", b"not a workbook"), ("a.json", b"{oops"), ("a.csv", b"")],
)
def test_unreadable_files_are_refused(tmp_path: Path, name: str, content: bytes) -> None:
    with pytest.raises(IngestError):
        one(tmp_path, name, content)


def test_missing_and_empty_folders_are_refused(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="does not exist"):
        Engine.from_files([tmp_path / "nothing.csv"])
    with pytest.raises(IngestError, match="No supported files"):
        Engine.from_files([tmp_path])


def test_queries_cannot_reach_other_files(shop: Engine) -> None:
    with pytest.raises(duckdb.Error):
        shop.con.execute("SELECT * FROM read_text('/etc/hostname')")
