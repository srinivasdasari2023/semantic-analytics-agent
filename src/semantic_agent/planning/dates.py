"""Read periods and time steps from a question, relative to the last date in the data."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import cast

from ..compiler import add_months
from ..query import Grain, Period

MONTHS = {
    name: number
    for number, names in enumerate(
        [
            "january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul",
            "august aug", "september sep sept", "october oct", "november nov", "december dec",
        ],
        1,
    )
    for name in names.split()
}  # fmt: skip
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
YEAR = r"(?:19|20)\d\d"
UNITS = {"day": 1, "week": 7, "month": 1, "quarter": 3, "year": 12}
ADVERBS = {"daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter"}
ADVERBS |= {"yearly": "year", "annually": "year", "annual": "year"}
NUMBERS = {
    word: number
    for number, word in enumerate(
        [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ],
        1,
    )
} | {"fifteen": 15, "twenty": 20}


@dataclass
class TimeWords:
    rest: str  # the question without the words that were understood here
    periods: list[Period] = field(default_factory=list)
    grain: Grain | None = None
    average_over: Grain | None = None
    trend: bool = False
    notes: list[str] = field(default_factory=list)


def number(text: str) -> int | None:
    return int(text) if text.isdigit() else NUMBERS.get(text)


def span(start: date, unit: str, count: int = 1) -> Period:
    """``count`` whole units from ``start``."""
    if unit in {"day", "week"}:
        end = start + timedelta(days=UNITS[unit] * count)
    else:
        end = add_months(start, UNITS[unit] * count)
    return Period(start=start, end=end - timedelta(days=1))


def floor(day: date, unit: str) -> date:
    if unit == "day":
        return day
    if unit == "week":
        return day - timedelta(days=day.weekday())
    if unit == "month":
        return day.replace(day=1)
    if unit == "quarter":
        return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    return date(day.year, 1, 1)


def back(start: date, unit: str, count: int) -> date:
    if unit in {"day", "week"}:
        return start - timedelta(days=UNITS[unit] * count)
    return add_months(start, -UNITS[unit] * count)


def read_dates(text: str, last: date | None) -> TimeWords:
    for position, word in enumerate(("first", "second", "third", "fourth"), 1):
        text = re.sub(rf"\b{word} quarter\b", f"q{position}", text)
    result = TimeWords(text)
    anchor = last or date.today()

    def take(pattern: str) -> re.Match[str] | None:
        match = re.search(rf"(?<![\w-]){pattern}(?![\w-])", result.rest)
        if match:
            result.rest = f"{result.rest[: match.start()]} | {result.rest[match.end() :]}"
        return match

    def point(words: str) -> Period | None:
        """One date, month, quarter or year, as a period."""
        words = re.sub(r"\b(the|of|year|beginning|start|end)\b", " ", words)
        words = " ".join(words.replace(",", " ").split())
        if m := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", words):
            try:
                day = date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                return None
            return Period(start=day, end=day)
        if m := re.fullmatch(rf"({YEAR})", words):
            return span(date(int(m[1]), 1, 1), "year")
        if m := re.fullmatch(rf"q([1-4]) ?({YEAR})?", words):
            year = int(m[2]) if m[2] else _year_with(int(m[1]) * 3 - 2)
            return span(date(year, int(m[1]) * 3 - 2, 1), "quarter")
        if m := re.fullmatch(rf"({YEAR})[- ]?q([1-4])", words):
            return span(date(int(m[1]), int(m[2]) * 3 - 2, 1), "quarter")
        if m := re.fullmatch(rf"({MONTH}) ?({YEAR})?", words):
            month = MONTHS[m[1]]
            return span(date(int(m[2]) if m[2] else _year_with(month), month, 1), "month")
        if m := re.fullmatch(rf"(\d\d?)(?:st|nd|rd|th)? ({MONTH}) ?({YEAR})?", words):
            return _day(int(m[1]), MONTHS[m[2]], m[3])
        if m := re.fullmatch(rf"({MONTH}) (\d\d?)(?:st|nd|rd|th)? ?({YEAR})?", words):
            return _day(int(m[2]), MONTHS[m[1]], m[3])
        return None

    def _year_with(month: int) -> int:
        """The latest year in which the data reaches this month."""
        year = anchor.year if month <= anchor.month else anchor.year - 1
        result.notes.append(f"No year was given, so {year} was used.")
        return year

    def _day(day: int, month: int, year: str | None) -> Period | None:
        try:
            value = date(int(year) if year else _year_with(month), month, day)
        except ValueError:
            return None
        return Period(start=value, end=value)

    dates = (
        rf"(?:\d{{4}}-\d\d-\d\d|q[1-4] ?(?:of )?(?:{YEAR})?|{YEAR}[- ]?q[1-4]"
        rf"|\d\d?(?:st|nd|rd|th)? (?:of )?(?:{MONTH}),?(?: {YEAR})?"
        rf"|(?:{MONTH}) \d\d?(?:st|nd|rd|th)?(?!\d),?(?: {YEAR})?"
        rf"|(?:{MONTH}),? ?(?:of )?(?:{YEAR})?|{YEAR})"
    )
    unit = r"(day|week|month|quarter|year)"

    # Steps in time
    if (m := take(r"average (daily|weekly|monthly|quarterly|yearly|annual)")) or (
        m := take(r"(daily|weekly|monthly|quarterly|yearly|annual) average")
    ):
        result.average_over = cast(Grain, ADVERBS[m[1]])
        result.rest = result.rest.replace("|", "average", 1)
    elif re.search(r"\b(average|mean)\b", result.rest) and (m := take(rf"(?:per|a|each) {unit}")):
        result.average_over = cast(Grain, m[1])
    if m := re.search(rf"\bby [^|]*?( and {unit})\b", result.rest):
        # "By category and quarter"
        result.grain = cast(Grain, m[2])
        result.rest = result.rest[: m.start(1)] + " | " + result.rest[m.end(1) :]
    elif (
        m := take(
            rf"(?:by|per|each|every|for each|for every|in each|split by|group(?:ed)? by) {unit}s?"
        )
    ) or (m := take(rf"{unit} (?:by|on|over) \1")):
        result.grain = cast(Grain, m[1])
    elif m := take(r"(?:on an? |by )?(daily|weekly|monthly|quarterly|yearly|annually)(?: basis)?"):
        result.grain = cast(Grain, ADVERBS[m[1]])
    elif m := re.search(rf"\b(?:which|what|best|worst|top \w+|top) {unit}s?\b", result.rest):
        result.grain = cast(Grain, m[1])
        result.rest = re.sub(rf"\b{m[1]}s?\b", " ", result.rest, count=1)
    if take(r"(?:over time|trends?|trending|timeline|history|evolution)"):
        result.trend = True

    # Periods
    if m := take(
        rf"(?:in |for |during )?(?:the )?(?:(first|second) half(?: of)?|h([12])) ?({YEAR})"
    ):
        half = 0 if m[1] == "first" or m[2] == "1" else 6
        first_day = date(int(m[3]), 1 + half, 1)
        result.periods.append(
            Period(start=first_day, end=span(date(int(m[3]), 6 + half, 1), "month").end)
        )
    if m := take(rf"(?:between|from) ({dates}) (?:and|to|until|till|through|-) ({dates})"):
        start, end = m[1], m[2]
        if re.fullmatch(rf"(?:{MONTH})", start) and (y := re.search(YEAR, end)):
            start = f"{start} {y[0]}"  # "from January to March 2024"
        first, second = point(start), point(end)
        if first and second and first.start and second.end and first.start <= second.end:
            result.periods.append(Period(start=first.start, end=second.end))
    elif m := take(rf"({YEAR}) ?(?:-|to) ?({YEAR})"):
        result.periods.append(Period(start=date(int(m[1]), 1, 1), end=date(int(m[2]), 12, 31)))
    if m := take(rf"(?:since|starting(?: from| in)?|from) ({dates})(?: onwards?)?"):
        if first := point(m[1]):
            result.periods.append(Period(start=first.start, end=None))
    elif m := take(rf"after ({dates})"):
        if (first := point(m[1])) and first.end:
            result.periods.append(Period(start=first.end + timedelta(days=1), end=None))
    elif m := take(rf"before ({dates})"):
        if (first := point(m[1])) and first.start:
            result.periods.append(Period(start=None, end=first.start - timedelta(days=1)))
    elif (m := take(rf"(?:until|till|up to) ({dates})")) and (first := point(m[1])):
        result.periods.append(Period(start=None, end=first.end))

    if m := take(
        rf"(?:in |over |during |for )?(?:the )?(?:last|past|previous) (\d+|{'|'.join(NUMBERS)}) {unit}s"
    ):
        count = number(m[1]) or 1
        start = back(anchor + timedelta(days=1), m[2], count)
        result.periods.append(Period(start=start, end=anchor))
    if take(r"(?:year to date|ytd)"):
        result.periods.append(Period(start=date(anchor.year, 1, 1), end=anchor))
    if take(r"(?:month to date|mtd)"):
        result.periods.append(Period(start=anchor.replace(day=1), end=anchor))
    if m := take(rf"(?:in |over |during |for )?(?:the )?(?:this|current) {unit}"):
        result.periods.append(span(floor(anchor, m[1]), m[1]))
        named = True
    else:
        named = False
    if m := take(rf"(?:in |over |during |for )?(?:the )?(last|latest|most recent|previous) {unit}"):
        start = floor(anchor, m[2])
        complete = floor(anchor + timedelta(days=1), m[2]) != start
        # After "this month", "last month" is the one before it.
        if named or not complete:
            start = back(start, m[2], 1)
        result.periods.append(span(start, m[2]))
    if take(r"(?:today|latest day)"):
        result.periods.append(Period(start=anchor, end=anchor))
    if take(r"yesterday"):
        day = anchor - timedelta(days=1)
        result.periods.append(Period(start=day, end=day))
    relative = r"\b(last|past|previous|this|current|today|yesterday|ytd|to date|latest)\b"
    if result.periods and last and re.search(relative, text):
        result.notes.append(f"Periods are counted from the last date in the data, {last}.")
    while m := take(rf"(?:in |on |during |for |of )?({dates})"):
        found = point(m[1])
        if not found:
            break
        result.periods.append(found)
    return result
