from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from conftest import SHOP, write
from semantic_agent.agent import Reply
from semantic_agent.cli import main
from semantic_agent.evaluate import matches


@pytest.fixture
def folder(tmp_path: Path) -> str:
    return str(write(tmp_path / "shop", SHOP))


def test_detect(folder: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "model.yaml"
    assert main(["detect", folder, "--output", str(out)]) == 0
    assert "orders.customer_id -> customers.customer_id" in capsys.readouterr().out
    assert main(["ask", folder, "--model", str(out), "-q", "total revenue"]) == 0
    assert "Revenue is 770." in capsys.readouterr().out
    assert main(["detect", folder, "--diagram"]) == 0
    assert "erDiagram" in capsys.readouterr().out


def test_ask(folder: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ask", folder, "-q", "revenue by month", "--sql"]) == 0
    text = capsys.readouterr().out
    assert "January 2024" in text and "SELECT" in text
    assert main(["ask", folder, "-q", "freight by category"]) == 1
    assert "You could ask:" in capsys.readouterr().out


def test_chat(
    folder: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = iter(["revenue by category", "what about 2025", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(typed))
    assert main(["chat", folder]) == 0
    assert "220" in capsys.readouterr().out


def test_errors(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert main(["detect", "/nothing/here"]) == 2
    monkeypatch.delenv("SEMANTIC_AGENT_TOKEN", raising=False)
    assert main(["serve", "--host", "0.0.0.0"]) == 2  # noqa: S104
    assert "SEMANTIC_AGENT_TOKEN" in capsys.readouterr().err


def test_serve(folder: str, monkeypatch: pytest.MonkeyPatch) -> None:
    started: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(options))
    assert main(["serve", folder, "--port", "9000"]) == 0
    assert started["port"] == 9000 and started["host"] == "127.0.0.1"


def test_demo_data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["demo-data", str(tmp_path / "demo")]) == 0
    assert len(list((tmp_path / "demo").iterdir())) == 7


def test_evaluate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "cache" / "tiny" / "tiny.sqlite"
    source.parent.mkdir(parents=True)
    with closing(sqlite3.connect(source)) as con, con:
        con.executescript(
            "CREATE TABLE city (id INTEGER PRIMARY KEY, name TEXT);"
            "CREATE TABLE sale"
            " (id INTEGER PRIMARY KEY, city_id INTEGER REFERENCES city, amount REAL);"
            "INSERT INTO city VALUES (1, 'Pune'), (2, 'Hosur');"
            "INSERT INTO sale VALUES (1, 1, 5), (2, 2, 7), (3, 2, 1);"
        )
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    folder = write(
        tmp_path / "eval",
        {
            "sources.yaml": (
                "tiny:\n  files:\n    - url: https://x.invalid/tiny.sqlite\n"
                f"      sha256: {digest}\n"
            ),
            "questions.yaml": (
                "tiny:\n  set: tuned\n  questions:\n"
                "    - {q: amount by city, sql: 'select c.name, sum(amount) from sale s"
                " join city c on c.id = s.city_id group by 1'}\n"
                "    - {q: total amount, sql: select 99}\n"
                "    - {q: amount on Mars, refuse: true}\n"
            ),
        },
    )
    arguments = ["evaluate", "--folder", str(folder), "--cache", str(tmp_path / "cache")]
    assert main([*arguments, "--min-right", "2"]) == 0
    text = capsys.readouterr().out
    assert "| tiny | 1 | 1 | 1 | 0 | 0 |" in text and "| tiny | tuned | 2 | 1 | 0 | 3 |" in text
    assert main([*arguments, "--min-right", "3"]) == 1
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="not the expected file"):
        main(arguments)


def test_matching_compares_values_not_only_counts() -> None:
    reply = Reply("answer", "", columns=[{}, {}, {}], rows=[["A", 1.0, 0.5], ["B", 2.0, 0.5]])
    assert matches([("B", 2), ("A", 1)], reply)
    assert not matches([("A", 2), ("B", 1)], reply)
    assert not matches([("A", 1)], reply)
