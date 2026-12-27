"""Read business files into DuckDB, and report every change made on the way."""

from __future__ import annotations

import csv
import itertools
import json
import re
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import openpyxl

from .text import identifier, label, quote, tokens
from .typing_rules import assign_types, parse_period

SUPPORTED = {
    ".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".json", ".jsonl", ".ndjson",
    ".parquet", ".db", ".sqlite", ".sqlite3", ".duckdb",
}  # fmt: skip
PREVIEW_ROWS = 40
TOTAL = r"^(grand |sub ?|sub-)?totals?\b.{0,20}$"


class IngestError(ValueError):
    """A file that cannot be read. The message is written for the person who supplied it."""


@dataclass
class LoadedTable:
    name: str
    source: str
    source_names: dict[str, str] = field(default_factory=dict)  # column -> original header


@dataclass
class Loaded:
    tables: list[LoadedTable] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("SET preserve_insertion_order = false")
    return con


def lock(con: duckdb.DuckDBPyConnection) -> None:
    """After loading, queries can reach neither files nor the network."""
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")


def load(con: duckdb.DuckDBPyConnection, paths: Iterable[Path]) -> Loaded:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files += sorted(p for p in path.iterdir() if p.suffix.lower() in SUPPORTED)
        elif not path.exists():
            raise IngestError(f"{path} does not exist.")
        else:
            files.append(path)
    if not files:
        raise IngestError(f"No supported files found. Supported: {', '.join(sorted(SUPPORTED))}.")
    result = Loaded()
    for file in files:
        _load_file(con, file, result)
    if not result.tables:
        raise IngestError("The files contain no tables with data.")
    return result


def _load_file(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    suffix = path.suffix.lower()
    try:
        if suffix in {".csv", ".tsv", ".txt"}:
            _load_csv(con, path, result)
        elif suffix in {".xlsx", ".xlsm"}:
            _load_excel(con, path, result)
        elif suffix in {".json", ".jsonl", ".ndjson"}:
            _load_json(con, path, result)
        elif suffix == ".parquet":
            _register(con, result, path.stem, path.name, f"read_parquet({_literal(path)})")
        elif suffix in {".db", ".sqlite", ".sqlite3"}:
            _load_sqlite(con, path, result)
        elif suffix == ".duckdb":
            _load_duckdb(con, path, result)
        else:
            raise IngestError(f"{path.name}: {suffix or 'this file type'} is not supported.")
    except IngestError:
        raise
    except (duckdb.Error, OSError, ValueError, KeyError, sqlite3.Error, csv.Error) as error:
        raise IngestError(f"{path.name} could not be read: {error}") from error
    except Exception as error:  # openpyxl raises many types for damaged workbooks
        raise IngestError(f"{path.name} could not be read. Is it damaged?") from error


def _literal(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


# --- Text files -------------------------------------------------------------------------------


def _decode(path: Path) -> tuple[Path, bool]:
    """Return a UTF-8 version of the file and whether it is a temporary copy."""
    head = path.read_bytes()[:4]
    encodings = ["utf-16"] if head[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            with path.open(encoding=encoding, newline="") as source:
                for _ in iter(lambda: source.read(1 << 20), ""):
                    pass
        except UnicodeError:
            continue
        if encoding == "utf-8-sig" and head[:3] != b"\xef\xbb\xbf":
            return path, False
        with (
            path.open(encoding=encoding, newline="") as source,
            tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="", suffix=".csv", delete=False
            ) as target,
        ):
            for chunk in iter(lambda: source.read(1 << 20), ""):
                target.write(chunk)
        return Path(target.name), True
    raise IngestError(f"{path.name}: the text encoding was not recognised.")


def _load_csv(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    readable, temporary = _decode(path)
    try:
        with readable.open(encoding="utf-8", newline="") as handle:
            sample = handle.read(200_000)
            handle.seek(0)
            delimiter = _delimiter(sample)
            preview = list(itertools.islice(csv.reader(handle, delimiter=delimiter), PREVIEW_ROWS))
            if not any(any(cell.strip() for cell in row) for row in preview):
                result.notes.append(f"{path.name} is empty and was skipped.")
                return
            handle.seek(0)
            _store_rows(con, csv.reader(handle, delimiter=delimiter), path.stem, path.name, result)
    finally:
        if temporary:
            readable.unlink()


def _delimiter(sample: str) -> str:
    lines = [line for line in sample.splitlines()[:PREVIEW_ROWS] if line.strip()]
    best, best_score = ",", 0.0
    for candidate in ",;\t|":
        widths = [len(row) for row in csv.reader(lines, delimiter=candidate)]
        common = max(set(widths), key=lambda w: (widths.count(w), w), default=1)
        score = widths.count(common) / len(widths) * min(common, 50) if common > 1 else 0
        if score > best_score:
            best, best_score = candidate, score
    return best


def _is_number(cell: str) -> bool:
    return bool(re.fullmatch(r"[-+(]?[$€£₹]?\s*\d[\d,]*\.?\d*\s*%?\)?", cell.strip()))


def _is_year(cell: str) -> bool:
    return bool(re.fullmatch(r"(19|20)\d\d(\.0)?", cell.strip()))


def _header_row(preview: list[list[str]]) -> int | None:
    """Index of the header row, or None when the file starts with data."""
    width = max(sum(1 for cell in row if cell.strip()) for row in preview)
    for index, row in enumerate(preview):
        filled = [cell for cell in row if cell.strip()]
        if len(filled) < max(1, 0.6 * width):
            continue  # a title or a blank line above the table
        if any(_is_number(cell) and not _is_year(cell) for cell in filled):
            return None
        if len(filled) > 1 and all(_is_year(cell) for cell in filled):
            return None
        below = next((r for r in preview[index + 1 :] if any(c.strip() for c in r)), None)
        dates = [
            i
            for i, cell in enumerate(row)
            if re.match(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}", cell.strip())
            and below
            and i < len(below)
            and re.match(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}", below[i].strip())
        ]
        return None if dates else index
    return 0


def _store_rows(
    con: duckdb.DuckDBPyConnection,
    rows: Iterator[list[str]],
    name: str,
    source: str,
    result: Loaded,
) -> None:
    """Find the header, then load the rows as text. Types are decided later, on all values."""
    preview = list(itertools.islice(rows, PREVIEW_ROWS))
    preview = [row for row in preview if any(cell.strip() for cell in row)]
    if not preview:
        return
    header_index = _header_row(preview)
    width = max(len(row) for row in preview)
    if header_index is None:
        header = [f"column {i + 1}" for i in range(width)]
        body = preview
        result.notes.append(f"{source} has no header row, so its columns are only numbered.")
    else:
        header = [cell.strip() for cell in preview[header_index]]
        body = preview[header_index + 1 :]
        if header_index:
            result.notes.append(f"{source}: skipped {header_index} line(s) above the header.")
    header += [""] * (width - len(header))
    used = [i for i in range(width) if header[i] or any(len(r) > i and r[i].strip() for r in body)]
    if not body or not used:
        result.notes.append(f"{source} has a header but no data and was skipped.")
        return
    names = [header[i] or f"column {i + 1}" for i in used]
    too_wide = 0
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="", suffix=".csv", delete=False
    ) as target:
        writer = csv.writer(target)
        for row in itertools.chain(body, rows):
            too_wide += any(cell.strip() for cell in row[width:])
            cells = [row[i].strip() if i < len(row) else "" for i in used]
            if any(cells):
                writer.writerow(cells)
    if too_wide:
        result.notes.append(f"{source}: {too_wide} row(s) have more cells than the header.")
    try:
        columns = ", ".join(f"'c{i}': 'VARCHAR'" for i in range(len(used)))
        _register(
            con,
            result,
            name,
            source,
            f"read_csv({_literal(target.name)}, header=false, columns={{{columns}}}, delim=',',"
            " quote='\"', escape='\"', auto_detect=false, max_line_size=10000000)",
            names,
        )
    finally:
        Path(target.name).unlink()


# --- Workbooks, JSON and databases ------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        midnight = value.time() == datetime.min.time()
        return value.date().isoformat() if midnight else value.isoformat(sep=" ")
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    return str(value)


def _load_excel(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = [s for s in book.worksheets if getattr(s, "sheet_state", "visible") == "visible"]
    hidden = len(book.worksheets) - len(sheets)
    if hidden:
        result.notes.append(f"{path.name}: {hidden} hidden sheet(s) were not read.")
    for sheet in sheets:
        generic = re.fullmatch(r"(?i)sheet ?\d*", sheet.title.strip()) and len(sheets) == 1
        name = path.stem if generic else sheet.title
        rows = ([_cell(v) for v in row] for row in sheet.iter_rows(values_only=True))
        _store_rows(con, rows, name, f"{path.name}, sheet {sheet.title}", result)
    book.close()


def _load_json(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        lists = {k: v for k, v in data.items() if _is_records(v)}
        groups = lists or {path.stem: [data]}
    elif _is_records(data):
        groups = {path.stem: data}
    else:
        raise IngestError(f"{path.name}: expected a list of records.")
    tables: dict[str, list[dict[str, str]]] = {}
    for name, records in groups.items():
        _flatten(name, records, tables)
    for name, flat in tables.items():
        header = list(dict.fromkeys(key for record in flat for key in record))
        rows = ([record.get(key, "") for key in header] for record in flat)
        _store_rows(con, itertools.chain([header], rows), name, f"{path.name}, {name}", result)


WRAPPERS = (["details"], ["detail"], ["info"], ["attributes"], ["properties"], ["data"])


def _is_records(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def _flatten(
    name: str, records: list[dict[str, Any]], tables: dict[str, list[dict[str, str]]]
) -> None:
    """Nested objects become columns. Nested lists become a table that points to its parent."""
    target = tables.setdefault(name, [])
    has_lists = any(_is_records(v) for r in records for v in r.values())
    entity = tokens(name)[-1] if tokens(name) else "row"
    id_field = next(
        (
            k
            for k in records[0]
            if tokens(k) in (["id"], [entity, "id"], [entity, "number"])
            and len({str(r.get(k)) for r in records}) == len(records)
        ),
        None,
    )
    link = f"{entity}_id"
    for number, record in enumerate(records, 1):
        flat: dict[str, str] = {}
        if has_lists and id_field is None:
            flat[link] = str(number)
        stack: list[tuple[str, Any]] = list(reversed(record.items()))
        while stack:
            key, value = stack.pop()
            if isinstance(value, dict):
                # A wrapper called "details" adds nothing to the name, unless names would clash.
                plain = tokens(key)[-1:] in WRAPPERS and not value.keys() & record.keys()
                stack += [(k if plain else f"{key} {k}", v) for k, v in reversed(value.items())]
            elif _is_records(value):
                parent = str(record[id_field]) if id_field else str(number)
                _flatten(key, [{link: parent} | child for child in value], tables)
            elif isinstance(value, list):
                flat[key] = ", ".join(_cell(v) for v in value)
            else:
                flat[key] = _cell(value)
        target.append(flat)


def _load_sqlite(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    source = sqlite3.connect(uri, uri=True)
    try:
        source.text_factory = lambda raw: raw.decode("utf-8", "replace")
        names = [
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for name in names:
            info = source.execute(f"PRAGMA table_info({quote(name)})").fetchall()
            columns = [row[1] for row in info if row[2].upper() != "BLOB"]
            if not columns:
                continue
            cursor = source.execute(f"SELECT {', '.join(map(quote, columns))} FROM {quote(name)}")
            rows = ([_cell(v) for v in row] for row in cursor)
            _store_rows(con, itertools.chain([columns], rows), name, f"{path.name}, {name}", result)
    finally:
        source.close()


def _load_duckdb(con: duckdb.DuckDBPyConnection, path: Path, result: Loaded) -> None:
    con.execute(f"ATTACH {_literal(path)} AS source_db (READ_ONLY)")
    try:
        names = con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables()"
            " WHERE database_name = 'source_db' ORDER BY ALL"
        ).fetchall()
        for schema, name in names:
            relation = f"source_db.{quote(schema)}.{quote(name)}"
            _register(con, result, name, f"{path.name}, {name}", relation)
    finally:
        con.execute("DETACH source_db")


# --- From raw rows to a typed table -----------------------------------------------------------


def _unique(name: str, taken: set[str]) -> str:
    candidate, number = name, 2
    while candidate in taken:
        candidate, number = f"{name}_{number}", number + 1
    taken.add(candidate)
    return candidate


def _register(
    con: duckdb.DuckDBPyConnection,
    result: Loaded,
    name: str,
    source: str,
    relation: str,
    headers: list[str] | None = None,
) -> None:
    raw = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
    headers = headers or [row[0] for row in raw]
    taken: set[str] = set()
    columns = [_unique(identifier(h), taken) for h in headers]
    select = ", ".join(
        f"{quote(r[0])} AS {quote(c)}" for r, c in zip(raw, columns, strict=True) if r[1] != "BLOB"
    )
    con.execute(f"CREATE OR REPLACE TABLE staging AS SELECT {select} FROM {relation}")
    table = _unique(identifier(name), {t.name for t in result.tables})
    names = {c: h for c, h in zip(columns, headers, strict=True)}
    _drop_total_rows(con, source, result.notes)
    names = _unpivot(con, table, names, source, result.notes)
    con.execute(f"ALTER TABLE staging RENAME TO {quote(table)}")
    result.notes += [f"{source}: {note}" for note in assign_types(con, table)]
    _drop_repeated_rows(con, table, source, result.notes)
    if _count(con, table) == 0:
        con.execute(f"DROP TABLE {quote(table)}")
        result.notes.append(f"{source} has no data and was skipped.")
        return
    result.tables.append(LoadedTable(table, source, names))


def _count(con: duckdb.DuckDBPyConnection, table: str, where: str = "true") -> int:
    row = con.execute(f"SELECT count(*) FROM {quote(table)} WHERE {where}").fetchone()
    return int(row[0]) if row else 0


def _text_columns(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    described = con.execute(f"DESCRIBE {quote(table)}").fetchall()
    return [row[0] for row in described if row[1] == "VARCHAR"]


def _drop_total_rows(con: duckdb.DuckDBPyConnection, source: str, notes: list[str]) -> None:
    """Remove "Total" rows typed under a table. Kept, they would double every sum."""
    text = _text_columns(con, "staging")
    if len(text) < 2:
        return
    says_total = " OR ".join(
        f"regexp_matches(lower(trim({quote(c)})), '{TOTAL}')" for c in text[:3]
    )
    has_blank = " OR ".join(f"coalesce(trim({quote(c)}), '') = ''" for c in text)
    # In a table without blanks, the label is alone in its row with numbers beside it.
    where = f"({says_total}) AND ({has_blank})"
    found = _count(con, "staging", where)
    if not found and len(text) >= 2:
        where = f"regexp_matches(lower(trim({quote(text[0])})), '^(grand |sub ?|sub-)?totals?$')"
        found = _count(con, "staging", where)
        found = found if found == 1 else 0
    if found:
        con.execute(f"DELETE FROM staging WHERE {where}")
        notes.append(f"{source}: removed {found} total row(s), which would be counted twice.")


def _unpivot(
    con: duckdb.DuckDBPyConnection,
    table: str,
    names: dict[str, str],
    source: str,
    notes: list[str],
) -> dict[str, str]:
    """Turn one column per month or year into one row per month or year."""
    present = [row[0] for row in con.execute("DESCRIBE staging").fetchall()]
    names = {c: names[c] for c in present}
    has_year = next((c for c in present if tokens(names[c]) in (["year"], ["fiscal", "year"])), "")
    periods: dict[str, date | str] = {}
    for column in present:
        period = parse_period(names[column])
        if period is not None:
            periods[column] = period
    if len(periods) < 3 or len(periods) == len(present):
        return names
    bare = all(isinstance(p, str) for p in periods.values())  # "Jan", without a year
    if not bare and any(isinstance(p, str) for p in periods.values()):
        return names
    numeric = " AND ".join(
        f"count({quote(c)}) FILTER (WHERE trim({quote(c)}::VARCHAR) <> '' AND NOT"
        f" regexp_matches({quote(c)}::VARCHAR, '\\d')) <= 0.1 * count(*)"
        for c in periods
    )
    row = con.execute(f"SELECT {numeric} FROM staging").fetchone()
    if not row or not row[0]:
        return names
    words = [w for w in tokens(table) if not re.fullmatch(r"n|\d+|sheet|data|by|month|year", w)]
    value = "_".join(words[-2:]) or "value"
    keep = [c for c in present if c not in periods]
    if value in keep:
        value = f"{value}_value"
    listed = ", ".join(quote(c) for c in periods)
    if bare and has_year:
        cases = " ".join(f"WHEN '{c}' THEN '{p}'" for c, p in periods.items())
        period_sql = f"trim({quote(has_year)}) || '-' || CASE period {cases} END || '-01'"
        keep.remove(has_year)
    else:
        cases = " ".join(f"WHEN '{c}' THEN '{p}'" for c, p in periods.items())
        period_sql = f"CASE period {cases} END"
    if bare and not has_year:
        notes.append(f"{source}: the months have no year, so they can't be compared over time.")
    kept = "".join(f"{quote(c)}, " for c in keep)
    con.execute(
        f"CREATE TABLE unpivoted AS SELECT {kept}{period_sql} AS period, {quote(value)}"
        f" FROM (UNPIVOT staging ON {listed} INTO NAME period VALUE {quote(value)})"
        f" WHERE trim({quote(value)}::VARCHAR) <> ''"
    )
    con.execute("DROP TABLE staging")
    con.execute("ALTER TABLE unpivoted RENAME TO staging")
    notes.append(f"{source}: turned {len(periods)} period columns into rows.")
    return {c: names[c] for c in keep} | {"period": "period", value: label(value)}


def _drop_repeated_rows(
    con: duckdb.DuckDBPyConnection, table: str, source: str, notes: list[str]
) -> None:
    """Remove exact copies of a row, only where that makes an identifier unique again.

    Without an identifier, two equal rows may be two real events, so they stay.
    """
    described = con.execute(f"DESCRIBE {quote(table)}").fetchall()
    ids = [
        row[0]
        for row in described
        if tokens(row[0])[-1] in {"id", "code", "number", "no", "key", "sku"}
    ]
    if not ids or len(described) < 2:
        return
    total = _count(con, table)
    row = con.execute(f"SELECT count(*) FROM (SELECT DISTINCT * FROM {quote(table)})").fetchone()
    distinct = int(row[0]) if row else total
    if distinct == total:
        return
    counts = con.execute(
        f"SELECT {', '.join(f'count(DISTINCT {quote(c)})' for c in ids)} FROM {quote(table)}"
    ).fetchone()
    if counts and distinct in counts:
        con.execute(f"CREATE TABLE deduplicated AS SELECT DISTINCT * FROM {quote(table)}")
        con.execute(f"DROP TABLE {quote(table)}")
        con.execute(f"ALTER TABLE deduplicated RENAME TO {quote(table)}")
        notes.append(f"{source}: removed {total - distinct} exact copies of rows.")
