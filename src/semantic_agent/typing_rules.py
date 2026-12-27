"""Decide what type each text column really is, looking at every value."""

from __future__ import annotations

import re
from datetime import date

import duckdb

from .text import quote, tokens

NULLS: tuple[str, ...]
NULLS = ("", "na", "n/a", "#n/a", "null", "nan", "nil", "-", "--", "?", "tbd", "none", "#ref!")
NULLS += ("#div/0!", "#value!", "(blank)")
TEXT_NULLS = ("", "#n/a", "n/a", "null", "nan", "#ref!", "#value!", "(blank)")
# Digits that are names, not quantities.
LABEL_WORDS = {"phone", "fax", "mobile", "zip", "postal", "postcode", "pin", "iban", "ssn", "gstin"}
MIN_SHARE = 0.9  # share of values that must fit before a column gets a type

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
CURRENCY = r"(?:[$€£₹¥]|\b(?:usd|eur|gbp|inr|aed|sgd|jpy|rs)\b\.?)"

DAY_FIRST = ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y"]
MONTH_FIRST = ["%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y", "%m/%d/%y", "%m-%d-%y"]
OTHER_DATES = [
    "%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%d-%b-%y", "%d %B %Y", "%b %d, %Y",
    "%B %d, %Y", "%b %d %Y",
]  # fmt: skip
MONTH_ONLY = ["%b %Y", "%b-%Y", "%b-%y", "%B %Y", "%Y-%m", "%m/%Y"]
TIMES = ["", " %H:%M", " %H:%M:%S", " %I:%M %p", " %I:%M:%S %p"]


def parse_period(header: str) -> date | str | None:
    """Read a column header as a period: a date, or "01" to "12" for a month without a year."""
    text = re.sub(r"[\s_\-/.']+", " ", header.strip().lower())
    text = re.sub(r"^(fy|cy) ?", "", text)
    if match := re.fullmatch(r"((?:19|20)\d\d)(?: 0)?", text):
        return date(int(match[1]), 1, 1)
    if match := re.fullmatch(r"((?:19|20)\d\d) (\d{1,2})(?: (\d{1,2})(?: 00:00:00)?)?", text):
        month, day = int(match[2]), int(match[3] or 1)
        return date(int(match[1]), month, day) if 1 <= month <= 12 and 1 <= day <= 28 else None
    if match := re.fullmatch(r"q([1-4]) ?((?:19|20)?\d\d)", text):
        return date(_year(match[2]), int(match[1]) * 3 - 2, 1)
    if match := re.fullmatch(r"((?:19|20)\d\d) ?q([1-4])", text):
        return date(int(match[1]), int(match[2]) * 3 - 2, 1)
    if match := re.fullmatch(r"([a-z]{3,9}) ?((?:19|20)?\d\d)?", text):
        name, year = match[1], match[2]
        full = ["january", "february", "march", "april", "may", "june", "july", "august"]
        full += ["september", "october", "november", "december"]
        for number, (short, long) in enumerate(zip(MONTHS, full, strict=True), 1):
            if name in (short, long, "sept" if short == "sep" else short):
                return date(_year(year), number, 1) if year else f"{number:02d}"
    return None


def _year(text: str) -> int:
    return int(text) + 2000 if len(text) == 2 else int(text)


def assign_types(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    """Convert text columns in place and return notes about values that did not fit."""
    notes: list[str] = []
    expressions: list[str] = []
    for name, kind, *_ in con.execute(f"DESCRIBE {quote(table)}").fetchall():
        column = quote(name)
        if kind == "VARCHAR":
            expression, note = _infer(con, table, name)
            expressions.append(f"{expression} AS {column}")
            if note:
                notes.append(f"{name}: {note}")
        elif kind.startswith(("STRUCT", "MAP", "UNION")) or kind.endswith("]"):
            expressions.append(f"{column}::VARCHAR AS {column}")
        elif kind.startswith("TIMESTAMP") and kind != "TIMESTAMP":
            expressions.append(f"{column}::TIMESTAMP AS {column}")
        elif kind in {"FLOAT", "HUGEINT", "UBIGINT", "UHUGEINT"}:
            expressions.append(f"{column}::DOUBLE AS {column}")
        else:
            expressions.append(column)
    con.execute(f"CREATE TABLE typed AS SELECT {', '.join(expressions)} FROM {quote(table)}")
    con.execute(f"DROP TABLE {quote(table)}")
    con.execute(f"ALTER TABLE typed RENAME TO {quote(table)}")
    return notes


def _one(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[object, ...]:
    row = con.execute(sql).fetchone()
    return row if row is not None else ()


def _infer(con: duckdb.DuckDBPyConnection, table: str, name: str) -> tuple[str, str]:
    """Return the SQL that converts a column, and a note for the reader."""
    column = f"trim({quote(name)})"
    null_list = ", ".join(f"'{n}'" for n in NULLS)
    value = f"CASE WHEN lower({column}) IN ({null_list}) THEN NULL ELSE {column} END"
    text_nulls = ", ".join(f"'{n}'" for n in TEXT_NULLS)
    as_text = f"CASE WHEN lower({column}) IN ({text_nulls}) THEN NULL ELSE {column} END"
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE sample_values AS"
        f" SELECT v, count(*) AS n FROM (SELECT {value} AS v FROM {quote(table)})"
        " WHERE v IS NOT NULL GROUP BY v"
    )
    total, distinct = _one(con, "SELECT coalesce(sum(n), 0)::BIGINT, count(*) FROM sample_values")
    if not total:
        return as_text, ""
    assert isinstance(total, int) and isinstance(distinct, int)
    words = set(tokens(name))

    if distinct <= 2:
        found = {str(r[0]).lower() for r in con.execute("SELECT v FROM sample_values").fetchall()}
        flag_name = words & {"is", "has", "flag", "active"}
        for yes, no in [("true", "false"), ("yes", "no"), ("y", "n"), ("t", "f"), ("1", "0")]:
            if found <= {yes, no} and (yes != "1" or flag_name) and (distinct == 2 or yes != "t"):
                return f"CASE lower({column}) WHEN '{yes}' THEN true WHEN '{no}' THEN false END", ""

    if not words & LABEL_WORDS:
        number = _infer_number(con, value, total, words)
        if number:
            return number
    dates = _infer_date(con, value, total)
    return dates or (as_text, "")


def _rejects(con: duckdb.DuckDBPyConnection, converted: str) -> str:
    rows = con.execute(
        f"SELECT v, n, sum(n) OVER () FROM sample_values WHERE {converted} IS NULL"
        " ORDER BY n DESC, v LIMIT 3"
    ).fetchall()
    if not rows:
        return ""
    examples = ", ".join(f"'{str(r[0])[:30]}'" for r in rows)
    return f"{rows[0][2]} value(s) could not be read and are treated as missing ({examples})"


def number_sql(value: str, european: bool = False) -> str:
    """SQL that reads "$1,200.50", "(300)" and "12 %" as numbers, or returns NULL."""
    bare = f"trim(regexp_replace(lower({value}), '{CURRENCY}', '', 'g'))"
    grouped = r"\d{1,3}(\.\d{3})+|\d+" if european else r"\d{1,3}(,\d{2,3})*,\d{3}|\d+"
    decimal = "," if european else r"\."
    pattern = rf"^\(?\s*[-+]?\s*({grouped})?({decimal}\d*)?(e[-+]?\d+)?\s*%?\s*\)?-?$"
    digits = f"regexp_replace({bare}, '[^0-9.,e+-]', '', 'g')"
    if european:
        digits = f"replace(replace({digits}, '.', ''), ',', '.')"
    else:
        digits = f"replace({digits}, ',', '')"
    unsigned = f"regexp_replace({digits}, '-$', '')"
    sign = f"CASE WHEN {bare} LIKE '(%' OR {bare} LIKE '%-' THEN -1 ELSE 1 END"
    return (
        f"CASE WHEN regexp_matches({bare}, '{pattern}') AND regexp_matches({bare}, '\\d')"
        f" THEN {sign} * TRY_CAST({unsigned} AS DOUBLE) END"
    )


def _infer_number(
    con: duckdb.DuckDBPyConnection, value: str, total: int, words: set[str]
) -> tuple[str, str] | None:
    plain, european = number_sql("v"), number_sql("v", european=True)
    fits, fits_european, padded, long = _one(
        con,
        f"SELECT coalesce(sum(n) FILTER (WHERE {plain} IS NOT NULL), 0),"
        f" coalesce(sum(n) FILTER (WHERE {european} IS NOT NULL), 0),"
        " count(*) FILTER (WHERE regexp_matches(v, '^0\\d+$')),"
        " count(*) FILTER (WHERE regexp_matches(v, '^\\d{16,}$')) FROM sample_values",
    )
    assert isinstance(fits, int) and isinstance(fits_european, int)
    if padded or long:
        return None  # "00417" is a code: as a number it would lose its zeros
    use_european = fits_european > fits
    if max(fits, fits_european) < MIN_SHARE * total:
        return None
    if words & {"date"} and _one(
        con,
        "SELECT bool_and(regexp_matches(v, '^(19|20)\\d\\d(0[1-9]|1[0-2])([0-2]\\d|3[01])$'))"
        " FROM sample_values",
    ) == (True,):
        return f"try_strptime({value}, '%Y%m%d')::DATE", ""
    sample = number_sql("v", use_european)
    scale, largest, integral = _one(
        con,
        "SELECT max(length(regexp_extract(v, '[.,](\\d+)\\D*$', 1))) FILTER (WHERE"
        f" regexp_matches(v, '{',' if use_european else '[.]'}\\d+\\D*$')),"
        f" max(abs({sample})), bool_and({sample} = trunc({sample})) FROM sample_values",
    )
    assert isinstance(largest, float)
    converted = number_sql(value, use_european)
    if integral and largest < 9e15:
        converted = f"({converted})::BIGINT"
    elif isinstance(scale, int) and scale <= 4 and largest < 1e13:
        converted = f"round({converted}, {scale})::DECIMAL(18, {scale})"
    note = _rejects(con, sample)
    if use_european:
        note = "; ".join(filter(None, ["read with a decimal comma", note]))
    return converted, note


def _infer_date(con: duckdb.DuckDBPyConnection, value: str, total: int) -> tuple[str, str] | None:
    def formats(bases: list[str]) -> str:
        return "[" + ", ".join(f"'{b}{t}'" for b in bases for t in TIMES) + "]"

    iso = (
        "CASE WHEN regexp_matches({v}, '^\\d{{4}}-\\d{{2}}-\\d{{2}}([ T]|$)')"
        " THEN TRY_CAST({v} AS TIMESTAMP) END"
    )
    day, month = (
        f"try_strptime(v, {formats(DAY_FIRST)})",
        f"try_strptime(v, {formats(MONTH_FIRST)})",
    )
    counts = _one(
        con,
        f"SELECT coalesce(sum(n) FILTER (WHERE d IS NOT NULL AND m IS NULL), 0),"
        " coalesce(sum(n) FILTER (WHERE d IS NULL AND m IS NOT NULL), 0),"
        " coalesce(sum(n) FILTER (WHERE d IS NOT NULL AND m IS NOT NULL AND d <> m), 0)"
        f" FROM (SELECT n, {day} AS d, {month} AS m FROM"
        " (SELECT * FROM sample_values USING SAMPLE reservoir(20000 ROWS) REPEATABLE (1)))",
    )
    only_day, only_month, either = (int(str(c)) for c in counts)
    month_first = only_month > only_day
    ordered = [*(MONTH_FIRST if month_first else DAY_FIRST)]
    ordered += DAY_FIRST if month_first else MONTH_FIRST
    # A two-digit year must be tried first: "%Y" would read "24" as the year 24.
    ordered.sort(key=lambda f: "%y" not in f)

    def convert(v: str) -> str:
        parts = [iso.format(v=v)]
        parts += [f"try_strptime({v}, {formats(ordered)})"]
        parts += [f"try_strptime({v}, {formats(OTHER_DATES)})"]
        months = ", ".join(f"'{f}'" for f in MONTH_ONLY)
        parts += [f"try_strptime({v}, [{months}])"]
        joined = f"coalesce({', '.join(parts)})"
        return f"CASE WHEN year({joined}) BETWEEN 1900 AND 2200 THEN {joined} END"

    fits, midnight = _one(
        con,
        "SELECT coalesce(sum(n) FILTER (WHERE d IS NOT NULL), 0),"
        " bool_and(d = date_trunc('day', d)) FROM"
        f" (SELECT n, {convert('v')} AS d FROM sample_values)",
    )
    share = int(str(fits)) / total
    if share < MIN_SHARE:
        if share < 0.5:
            return None
        note = f"only {share:.0%} of the values are dates, so the column was kept as text"
        return f"trim({value})", note
    notes = [_rejects(con, convert("v"))]
    if either and not only_day and not only_month:
        notes.append("dates such as 03/04/2024 are ambiguous and were read as day/month/year")
    elif only_day and only_month:
        order = "month/day/year" if month_first else "day/month/year"
        notes.append(f"dates are written in mixed order; unclear ones were read as {order}")
    kind = "DATE" if midnight else "TIMESTAMP"
    return f"({convert(value)})::{kind}", "; ".join(filter(None, notes))
