"""Measure detection and answers on public data. Run with ``semantic-agent evaluate``."""

from __future__ import annotations

import csv
import hashlib
import itertools
import math
import re
import sqlite3
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from .agent import Agent, Reply
from .engine import Engine
from .planning.rules import RulePlanner
from .text import identifier


@dataclass
class Detection:
    source: str
    expected: int
    used: int  # links that detection uses
    correct: int
    suggested: int  # true links that are only suggested
    missed: list[str]
    wrong: list[str]


@dataclass
class Check:
    source: str
    group: str
    question: str
    outcome: str  # right, wrong, asked (a reply without a figure where one was possible)
    reply: str


def fetch(sources: dict[str, Any], cache: Path) -> dict[str, list[Path]]:
    """Download each file once and check that it is the file that was measured."""
    found: dict[str, list[Path]] = {}
    for name, source in sources.items():
        for file in source["files"]:
            path = cache / name / file["url"].rsplit("/", 1)[1]
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                with urllib.request.urlopen(file["url"], timeout=120) as response:  # noqa: S310
                    path.write_bytes(response.read())
            if hashlib.sha256(path.read_bytes()).hexdigest() != file["sha256"]:
                raise ValueError(f"{path} is not the expected file. Delete it and try again.")
            found.setdefault(name, []).append(path)
    return found


def original(paths: Sequence[Path]) -> sqlite3.Connection:
    """Open the source files without any of this package's reading or cleaning."""
    if paths[0].suffix != ".csv":
        return sqlite3.connect(f"file:{paths[0]}?mode=ro", uri=True)
    con = sqlite3.connect(":memory:")
    for path in paths:
        with path.open(encoding="utf-8", newline="") as handle:
            header, *rows = csv.reader(handle)
        columns = ", ".join(f'"{name}" {_affinity(rows, i)}' for i, name in enumerate(header))
        con.execute(f'CREATE TABLE "{path.stem}" ({columns})')
        marks = ", ".join("?" * len(header))
        con.executemany(f'INSERT INTO "{path.stem}" VALUES ({marks})', rows)
    return con


def _affinity(rows: list[list[str]], column: int) -> str:
    try:
        for row in rows:
            float(row[column])
    except ValueError:
        return "TEXT"
    return "NUMERIC"


def declared_links(con: sqlite3.Connection) -> set[str]:
    """Declared single-column foreign keys, except from empty columns: nothing shows those."""
    links = set()
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for name in names:
        keys = con.execute(f'PRAGMA foreign_key_list("{name}")').fetchall()
        for _, group in itertools.groupby(keys, key=lambda k: k[0]):
            parts = list(group)
            parent, column = parts[0][2], parts[0][3]
            filled = con.execute(f'SELECT count("{column}") FROM "{name}"').fetchone()[0]
            if len(parts) == 1 and filled:
                links.add(link(name, column, parent))
    return links


def link(table: str, column: str, parent: str) -> str:
    return f"{identifier(table)}.{identifier(column)} > {identifier(parent)}"


def check_detection(name: str, engine: Engine, expected: set[str]) -> Detection:
    links = {link(r.table, r.column, r.parent): r.active for r in engine.model.relationships}
    used = {k for k, active in links.items() if active}
    return Detection(
        name,
        len(expected),
        len(used),
        len(used & expected),
        len((links.keys() - used) & expected),
        sorted(expected - links.keys()),
        sorted(used - expected),
    )


def same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
    return _text(a) == _text(b)


def _text(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime | date):
        return value.isoformat()[:10]
    # Two playlists called "Music" are shown as "Music (1)" and "Music (8)".
    return re.sub(r" \(([\w-]+)\)$", "", " ".join(str(value).split()))


def matches(expected: list[tuple[Any, ...]], reply: Reply, ties: bool = False) -> bool:
    """True when every reference column appears, row by row, in the reply's table.

    The reply may hold more columns, such as a share. With ``ties`` only the figures (the last
    column) are compared, because several names share the last place.
    """
    if len(expected) != len(reply.rows):
        return False
    if ties:
        expected = [row[-1:] for row in expected]
    width = len(expected[0]) if expected else 0
    for order in itertools.permutations(range(len(reply.columns)), width):
        actual = [tuple(row[i] for i in order) for row in reply.rows]
        if _same_rows(expected, actual):
            return True
    return False


def _same_rows(a: list[tuple[Any, ...]], b: list[tuple[Any, ...]]) -> bool:
    def order(row: tuple[Any, ...]) -> list[Any]:
        texts = [_text(v) for v in row if not isinstance(v, int | float)]
        return [texts, [float(v) for v in row if isinstance(v, int | float)]]

    return all(
        all(map(same, x, y))
        for x, y in zip(sorted(a, key=order), sorted(b, key=order), strict=True)
    )


def check_question(
    name: str, group: str, item: dict[str, Any], agent: Agent, con: sqlite3.Connection
) -> Check:
    reply = agent.ask(item["q"])
    answered = reply.kind == "answer"
    if item.get("refuse"):
        nothing = answered and all(v is None for row in reply.rows for v in row)
        outcome = "wrong" if answered and not nothing else "right"
        return Check(name, group, item["q"], outcome, reply.text)
    expected = con.execute(item["sql"]).fetchall()
    if "columns" in item:
        expected = [tuple(row[i] for i in item["columns"]) for row in expected]
    if not answered:
        outcome = "asked"
    elif item.get("count") and f"{expected[0][0]:,} " in reply.text:
        outcome = "right"  # a list that starts with the count
    else:
        outcome = "right" if matches(expected, reply, item.get("ties", False)) else "wrong"
    return Check(name, group, item["q"], outcome, reply.text)


def evaluate(folder: Path, cache: Path) -> tuple[list[Detection], list[Check]]:
    sources = yaml.safe_load((folder / "sources.yaml").read_text(encoding="utf-8"))
    questions = yaml.safe_load((folder / "questions.yaml").read_text(encoding="utf-8"))
    detections, checks = [], []
    for name, paths in fetch(sources, cache).items():
        con = original(paths)
        engine = Engine.from_files(paths)
        listed = {
            link(child.partition(".")[0], child.partition(".")[2], parent)
            for child, _, parent in (x.partition(" > ") for x in sources[name].get("links", []))
        }
        detections.append(check_detection(name, engine, listed or declared_links(con)))
        agent = Agent(engine, RulePlanner(engine.con, engine.model))
        for key, block in questions.items():
            if block.get("source", key) == name:
                group = block["set"]
                checks += [check_question(name, group, q, agent, con) for q in block["questions"]]
        con.close()
    return detections, checks


def report(detections: list[Detection], checks: list[Check], every: bool = False) -> str:
    lines = [
        "## Links between tables",
        "",
        "| Data | Real links | Links used | Correct | Only suggested | Missed |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {d.source} | {d.expected} | {d.used} | {d.correct} | {d.suggested} | {len(d.missed)} |"
        for d in detections
    ]
    for d in detections:
        lines += [f"- {d.source}: wrong link {x}" for x in d.wrong]
        lines += [f"- {d.source}: missed {x}" for x in d.missed]
    lines += ["", "## Questions", "", "| Data | Set | Right | Wrong | Asked back | Total |"]
    lines += ["|---|---|---|---|---|---|"]
    for (source, group), items in itertools.groupby(checks, key=lambda c: (c.source, c.group)):
        found = [c.outcome for c in items]
        counts = " | ".join(str(found.count(x)) for x in ("right", "wrong", "asked"))
        lines.append(f"| {source} | {group} | {counts} | {len(found)} |")
    lines += ["", "## Details" if every else "## Not right", ""]
    lines += [
        f"- [{c.outcome}] {c.source}: {c.question}\n  - {c.reply}"
        for c in checks
        if every or c.outcome != "right"
    ]
    return "\n".join(lines)
