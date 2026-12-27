"""Write the answer. Every figure in the text is copied from the result by this code."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .compiler import ResultColumn
from .engine import Result
from .model import SemanticModel
from .query import described, during
from .text import join_words, label, plural, singular


@dataclass
class Answer:
    text: str
    notes: list[str] = field(default_factory=list)
    chart: str | None = None  # "bar", "line" or None


def number(value: Any, unit: str = "") -> str:
    if value is None:
        return "no value"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, int | float):
        return str(value)
    if unit == "share":
        return f"{value * 100:,.1f}%"
    if unit == "percent":
        return f"{value:,.1f}%"
    if isinstance(value, int) or float(value).is_integer():
        return f"{int(value):,}"
    if unit == "money":
        return f"{value:,.2f}"
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.3g}"


def bucket(value: Any, grain: str | None) -> str:
    if not isinstance(value, date):
        return "no date" if value is None else str(value)
    if grain == "year":
        return str(value.year)
    if grain == "quarter":
        return f"Q{(value.month + 2) // 3} {value.year}"
    if grain == "month":
        return value.strftime("%B %Y")
    text = f"{value.day} {value.strftime('%B %Y')}"
    return f"the week of {text}" if grain == "week" else text


def group(value: Any) -> str:
    if value is None:
        return "(not recorded)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def write(result: Result, model: SemanticModel) -> Answer:
    answer = _write(result, model)
    answer.text = answer.text[:1].upper() + answer.text[1:]
    if result.truncated:
        answer.notes.append(f"Only the first {len(result.rows):,} rows are shown.")
    return answer


def _write(result: Result, model: SemanticModel) -> Answer:
    query, notes = result.query, list(result.notes)
    where = _scope(result, model)
    if query.kind == "without":
        return _without(result, model, where, notes)
    if query.kind == "rows":
        table = model.table(query.entity or "")
        count = len(result.rows)
        if not count:
            return Answer(f"I found no {table.entities if table else 'records'}{where}.", notes)
        if count == 1 and len(result.columns) == 2:
            row = result.rows[0]
            return Answer(f"The {result.columns[1].label} of {row[0]} is {group(row[1])}.", notes)
        entity = (table.entity if count == 1 else table.entities) if table else "records"
        if result.matched and result.matched > count:
            found = f"{result.matched:,} {entity}{where}"
            return Answer(f"There are {found}. Here are the first {count}.", notes)
        first = "the first " if count == query.limit else ""
        return Answer(
            f"Here {'is' if count == 1 else 'are'} {first}{count} {entity}{where}.", notes
        )
    if not result.rows:
        return Answer(f"No data matches that question{where}.", notes)
    metric_at = result.column("metric")
    assert metric_at is not None
    metric = result.columns[metric_at]
    name = _metric_words(result, model, metric)
    if result.driver:
        return _drivers(result, name, where, notes)
    if query.count_groups:
        limits = _limits(result, model)
        what = metric.label.removeprefix("number of ")
        return Answer(f"There are {number(result.rows[0][0])} {what}{limits}{where}.", notes)
    groups = [i for i, c in enumerate(result.columns) if c.kind == "group"]
    time = result.column("time")
    if not groups and time is None:
        return _single(result, model, where, notes)
    if time is not None and not groups and query.sort in {None, "time"}:
        return _trend(result, metric_at, time, name, where, notes)
    return _ranking(result, model, metric_at, groups, time, name, where, notes)


def _metric_words(result: Result, model: SemanticModel, metric: ResultColumn) -> str:
    over = result.query.average_over
    if not over:
        return metric.label
    table = model.table(over)
    return f"average {metric.label} per {table.entity if table else over}"


def _scope(result: Result, model: SemanticModel) -> str:
    """ " for customer country Germany in 2024": what the figure covers."""
    parts = []
    for item in [*result.query.filters]:
        found = model.column(item.field)
        name = item.field
        if found:
            table, column = found
            name = table.entity if column.name == table.label_column else label(column.name)
        values = join_words([str(v) for v in item.values], "or")
        if len(item.values) > 5:
            values = f"any of {len(item.values)} values"
        flag = found and (column.type == "boolean" or {*column.values} == {"0", "1"})
        if flag and item.op == "=" and len(item.values) == 1:
            values = "= yes" if item.values[0].lower() in {"true", "1"} else "= no"
        words = {"=": "", "!=": "not ", "contains": "containing ", "is_missing": "missing"}
        words |= {">": "over ", ">=": "at least ", "<": "under ", "<=": "at most "}
        parts.append(f"{name} {words[item.op]}{values}".strip())
    text = f" for {join_words(parts)}" if parts else ""
    if result.period:
        text += f" {during(result.period)}"
    return text


def _limits(result: Result, model: SemanticModel) -> str:
    words = {">": "more than", ">=": "at least", "<": "less than", "<=": "at most", "=": "exactly"}
    words |= {"!=": "other than"}
    parts = []
    for condition in result.query.having:
        metric = model.metric(condition.metric)
        name = metric.label if metric else condition.metric
        value = number(condition.value, metric.unit if metric else "")
        if name.startswith("number of "):
            parts.append(f"{words[condition.op]} {value} {name.removeprefix('number of ')}")
        else:
            parts.append(f"{name} of {words[condition.op]} {value}")
    return f" with {join_words(parts)}" if parts else ""


def _change(now: Any, before: Any, unit: str) -> str:
    """ "up 12.0% from 1,200 to 1,344" """
    if now is None or before is None:
        return "with nothing to compare it with"
    if now == before:
        return "unchanged"
    direction = "up" if now > before else "down"
    if unit in {"share", "percent"}:
        points = abs(now - before) * (100 if unit == "share" else 1)
        return f"{direction} {points:.1f} percentage points from {number(before, unit)}"
    if not before:
        return f"up from {number(before, unit)}"
    percent = number(abs(now - before) / abs(before), "share")
    return f"{direction} {percent} from {number(before, unit)}"


def _single(result: Result, model: SemanticModel, where: str, notes: list[str]) -> Answer:
    row = result.rows[0]
    parts: list[str] = []
    for i, column in enumerate(result.columns):
        if column.kind != "metric":
            continue
        name = _metric_words(result, model, column)
        text = f"{name}{where if not parts else ''} {_is(name)} {number(row[i], column.unit)}"
        if name.startswith("number of ") and result.query.compare == "none" and not parts:
            what = name.removeprefix("number of ")
            verb = "is" if row[i] == 1 else "are"
            if row[i] == 1:
                what = " ".join([*what.split()[:-1], singular(what.split()[-1])])
            parts.append(f"there {verb} {number(row[i])} {what}{where}")
            continue
        if row[i] is None:
            return Answer(f"There is no data on {name}{where}.", notes)
        if result.query.compare != "none":
            text += f", {_change(row[i], row[i + 1], column.unit)} {_earlier(result)}"
        parts.append(text)
    return Answer(f"{join_words(parts)}.", notes)


def _earlier(result: Result) -> str:
    words = during(result.previous)
    return f"({described(result.previous)})" if words.startswith("from") else words


def _is(name: str) -> str:
    if name.startswith(("number of", "average", "highest", "lowest", "median")):
        return "is"
    last = name.split()[-1]
    return "are" if last == plural(last) and last not in {"sales"} and last.endswith("s") else "is"


def _trend(result: Result, at: int, time: int, name: str, where: str, notes: list[str]) -> Answer:
    unit, grain = result.columns[at].unit, result.query.grain
    rows = [r for r in result.rows if r[at] is not None and r[time] is not None]
    if not rows:
        return Answer(f"No data matches that question{where}.", notes)
    if len(rows) == 1:
        only = rows[0]
        return Answer(
            f"{name}{where} is {number(only[at], unit)} ({bucket(only[time], grain)}).", notes
        )
    first, last = rows[0], rows[-1]
    high, low = max(rows, key=lambda r: r[at]), min(rows, key=lambda r: r[at])
    text = (
        f"{name}{where} went from {number(first[at], unit)} in {bucket(first[time], grain)} to"
        f" {number(last[at], unit)} in {bucket(last[time], grain)}. The highest was"
        f" {number(high[at], unit)} in {bucket(high[time], grain)} and the lowest"
        f" {number(low[at], unit)} in {bucket(low[time], grain)}."
    )
    running = result.column("running")
    if running is not None:
        text = (
            f"{name}{where} adds up to {number(last[running], unit)} by the end of"
            f" {bucket(last[time], grain)}."
        )
    change = result.column("change_percent")
    if change is not None:
        changed = [r for r in rows if r[change] is not None]
        if changed:
            best = max(changed, key=lambda r: r[change])
            worst = min(changed, key=lambda r: r[change])
            earlier = (
                "a year earlier"
                if result.query.compare == "previous_year"
                else f"the {grain} before"
            )
            text = (
                f"Compared with {earlier}, {name}{where} rose most in {bucket(best[time], grain)}"
                f" ({number(best[change], 'share')}) and least in {bucket(worst[time], grain)}"
                f" ({number(worst[change], 'share')})."
            )
    return Answer(text, notes, "line")


def _ranking(
    result: Result,
    model: SemanticModel,
    at: int,
    groups: list[int],
    time: int | None,
    name: str,
    where: str,
    notes: list[str],
) -> Answer:
    query, rows = result.query, result.rows
    unit, grain = result.columns[at].unit, query.grain
    keys = [*groups, *([time] if time is not None else [])]

    def named(row: tuple[Any, ...]) -> str:
        words = [bucket(row[i], grain) if i == time else group(row[i]) for i in keys]
        return " / ".join(words)

    def value(row: tuple[Any, ...]) -> str:
        text = number(row[at], unit)
        share = result.column("share")
        if share is not None:
            text += f" ({number(row[share], 'share')} of the total)"
        elif query.compare != "none" and row[at + 1] is not None:
            text += f" ({_change(row[at], row[at + 1], unit)})"
        return text

    chart = None
    if len(rows) > 1:
        chart = "line" if time is not None else "bar"
    limits = _limits(result, model)
    share = result.column("share")
    if query.show_only and share is not None and len(rows) == 1:
        row = rows[0]
        text = f"{named(row)} has {number(row[share], 'share')} of all {name}{where}:"
        return Answer(f"{text} {number(row[at], unit)}.", notes)
    if len(rows) == 1:
        head = "highest" if query.sort in {None, "metric_desc"} else "lowest"
        if query.sort and query.sort.startswith("change"):
            grew = "rose" if query.sort == "change_desc" else "fell"
            return Answer(
                f"{named(rows[0])} {grew} most: {name}{where} is {value(rows[0])}.", notes
            )
        if query.limit:
            return Answer(
                f"{named(rows[0])} has the {head} {name}{where}: {value(rows[0])}.", notes
            )
        return Answer(f"{name}{where} for {named(rows[0])} is {value(rows[0])}.", notes)
    if query.limit_per or (len(keys) > 1 and query.sort in {None, "time"}):
        what = join_words([result.columns[i].label for i in keys])
        best = max((r for r in rows if r[at] is not None), key=lambda r: r[at], default=rows[0])
        return Answer(
            f"Here is {name} by {what}{limits}{where}. The highest single figure is"
            f" {number(best[at], unit)}, for {named(best)}.",
            notes,
            chart if len(keys) == 2 and time is not None else None,
        )
    what = result.columns[keys[0]].label
    head, _, tail = what.partition(" (")  # "region (by customer)"
    many = plural(head) + (f" ({tail}" if tail else "") if len(keys) == 1 else "combinations"
    listed = join_words([f"{named(r)} with {value(r)}" for r in rows[1:3]])
    order = query.sort or "metric_desc"
    if order.startswith("change"):
        lead = "changed most upwards" if order == "change_desc" else "changed most downwards"
        text = f"{named(rows[0])} {lead}: {name}{where} is {value(rows[0])}, then {listed}."
    elif query.limit or limits:
        head = "lowest" if order == "metric_asc" else "highest"
        text = f"{len(rows):,} {many}{limits}. {named(rows[0])} has the {head} {name}{where} with"
        text = f"{text} {value(rows[0])}, followed by {listed}."
        if not limits:
            text = text.split(". ", 1)[1]
    else:
        text = f"{named(rows[0])} leads {name}{where} with {value(rows[0])}, followed by {listed}."
        if len(rows) > 3 and not result.truncated:
            text += f" There are {len(rows):,} {many} in all."
    return Answer(text, notes, chart if len(keys) == 1 else None)


def _drivers(result: Result, name: str, where: str, notes: list[str]) -> Answer:
    now = result.column("metric")
    change = result.column("change")
    assert now is not None and change is not None
    unit = result.columns[now].unit
    total = sum(r[change] or 0 for r in result.rows)
    current = sum(r[now] or 0 for r in result.rows)
    before = current - total
    if not total:
        return Answer(f"{name}{where} did not change.", notes)
    same = [r for r in result.rows if (r[change] or 0) * total > 0]
    against = [r for r in reversed(result.rows) if (r[change] or 0) * total < 0]
    moved = "rose" if total > 0 else "fell"

    def item(row: tuple[Any, ...]) -> str:
        sign = "+" if (row[change] or 0) > 0 else "\u2212"
        return f"{group(row[0])} ({sign}{number(abs(row[change]), unit)})"

    text = (
        f"{name}{where} {moved} by {number(abs(total), unit)}, from {number(before, unit)} in"
        f" {described(result.previous)} to {number(current, unit)}. Split by {result.driver},"
        f" the change came mostly from {join_words([item(r) for r in same[:3]])}."
    )
    if against:
        text += f" In the other direction: {join_words([item(r) for r in against[:2]])}."
    return Answer(text, notes, "bar")


def _without(result: Result, model: SemanticModel, where: str, notes: list[str]) -> Answer:
    table, other = model.table(result.query.entity or ""), model.table(result.query.other or "")
    assert table is not None and other is not None
    count = result.rows[0][0] if result.query.count_groups else len(result.rows)
    if result.matched and result.matched > count:
        count = result.matched
        notes.append(f"Only the first {len(result.rows):,} are listed.")
    who = table.entity if count == 1 else table.entities
    have = "has" if count == 1 else "have"
    if not count:
        return Answer(f"Every {table.entity} has at least one {other.entity}{where}.", notes)
    names = ""
    if not result.query.count_groups:
        shown = [group(r[0]) for r in result.rows[:5]]
        names = f": {join_words(shown)}" if count <= 5 else f", such as {join_words(shown[:3])}"
    return Answer(f"{number(count)} {who} {have} no {other.entities}{where}{names}.", notes)
