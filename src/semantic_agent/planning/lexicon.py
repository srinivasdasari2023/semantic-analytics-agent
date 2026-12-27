"""The words of a data set: its metrics, columns, tables and the values in them."""

from __future__ import annotations

import difflib
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

import duckdb

from ..detect.words import ADDITIVE, MONEY, NOT_ADDITIVE
from ..model import Additivity, Role, SemanticModel, Table
from ..text import canonical, quote, singular, stem, tokens

MAX_VALUES = 20_000
# Last words of a metric's name that are clear enough on their own.
PARTIAL = (ADDITIVE | NOT_ADDITIVE) - {
    "rate", "percent", "percentage", "ratio", "total", "unit", "average", "minimum", "maximum",
}  # fmt: skip
Words = tuple[str, ...]


@dataclass(frozen=True)
class Meaning:
    kind: Literal["metric", "column", "table", "value"]
    ref: str  # metric name, table.column or table
    weight: float = 1.0
    value: str = ""


class Lexicon:
    def __init__(self, con: duckdb.DuckDBPyConnection, model: SemanticModel) -> None:
        self.model = model
        self.terms: dict[Words, list[Meaning]] = defaultdict(list)
        self.values: dict[Words, list[Meaning]] = defaultdict(list)
        self.flags: set[str] = set()
        self.names: dict[str, list[str]] = {}  # label column -> its values, for partial names
        # "Item" usually means product, but not in data that has a table for each of them.
        entities = [tokens(t.entity) for t in model.tables]
        self.apart = {
            word
            for one in entities
            for other in entities
            if one != other and canonical(" ".join(one)) == canonical(" ".join(other))
            for word in {*one} ^ {*other}
        }
        for metric in model.metrics:
            for position, text in enumerate([metric.label, *metric.synonyms]):
                weight = (3 if position == 0 else 2) + 0.5 * metric.confidence
                weight += 0.4 if metric.name == model.primary_metric else 0
                self._add(text, Meaning("metric", metric.name, weight))
            last = self.normal(metric.label)[-1]
            if metric.agg != "count" and last in PARTIAL:
                self._add(last, Meaning("metric", metric.name, 1.2))  # "target" in "sales target"
        self._first_words()
        for table in model.tables:
            self._add(table.entity, Meaning("table", table.name, 2))
            self._add(table.entity.split()[-1], Meaning("table", table.name, 1))
            for text in table.synonyms:
                self._add(text, Meaning("table", table.name, 2))
            for column in table.columns:
                self._column_terms(table.name, column.name)
                if column.role is Role.DIMENSION and column.type in {"text", "boolean", "integer"}:
                    self._values(con, table.name, column.name)
            self._bridge(table)
        self.vocabulary = {w for words in self.terms for w in words if len(w) > 3}
        self.value_words = {w for words in self.values for w in words if len(w) > 4}

    def normal(self, text: str) -> Words:
        """The words of a phrase in the form in which terms are stored."""
        return tuple(word if word in self.apart else canonical(word)[0] for word in tokens(text))

    def _first_words(self) -> None:
        """ "Tax" is enough for "tax paid" when no other amount has that word."""
        amounts = [m for m in self.model.metrics if m.additivity is Additivity.FULL]
        for word in MONEY:
            named = [m for m in amounts if m.agg != "count" and word in tokens(m.label)]
            if len(named) == 1 and tokens(named[0].label)[-1] != word:
                self._add(word, Meaning("metric", named[0].name, 1.2))

    def _bridge(self, table: Table) -> None:
        """ "Film category" is a table of links; what people mean is the category."""
        if table.label_column or any(
            c.role in {Role.MEASURE, Role.DIMENSION} for c in table.columns
        ):
            return
        for rel in self.model.relationships:
            parent = self.model.table(rel.parent)
            if not rel.active or rel.table != table.name or not parent or not parent.label_column:
                continue
            if self.normal(table.entity)[-1:] == self.normal(parent.entity)[-1:]:
                target = f"{parent.name}.{parent.label_column}"
                self._add(table.entity, Meaning("column", target, 3))

    def _add(self, text: str, meaning: Meaning) -> None:
        words = self.normal(text)
        known = {(m.kind, m.ref) for m in self.terms[words]}
        if words and (meaning.kind, meaning.ref) not in known:
            self.terms[words].append(meaning)

    def _column_terms(self, table_name: str, column_name: str) -> None:
        table = self.model.table(table_name)
        column = table.column(column_name) if table else None
        if table is None or column is None or column.role is Role.MEASURE:
            return
        ref = f"{table_name}.{column_name}"
        name = column.name
        if column.role is Role.FOREIGN_KEY:
            parent = next(
                r
                for r in self.model.relationships
                if (r.table, r.column) == (table_name, name) and r.active
            )
            target = self.model.table(parent.parent)
            # "Shipping address city": reach the parent through this particular link.
            words = [w for w in self.normal(name) if w not in {"id", "key", "code", "number"}]
            if target and target.label_column and words != [*self.normal(target.entity)]:
                self._add(
                    " ".join(words),
                    Meaning("column", f"{target.name}.{target.label_column}@{name}", 2.5),
                )
            return
        weight = 2.0 if column.role is not Role.DETAIL else 1.0
        if name == table.label_column:
            self._add(table.entity, Meaning("column", ref, 2.6))
            self._add(table.entity.split()[-1], Meaning("column", ref, 1.2))
            self._add(f"{table.entity} name", Meaning("column", ref, 3))
        if canonical(name) not in (["name"], ["id"], ["title"], ["description"]):
            self._add(name, Meaning("column", ref, weight))
            parts = name.split("_")
            if len(parts) > 1 and column.role is Role.DIMENSION and parts[-1] not in {"name", "id"}:
                self._add(parts[-1], Meaning("column", ref, weight - 1))  # country in ship_country
        if table.entity not in name:
            self._add(f"{table.entity} {name}", Meaning("column", ref, weight + 0.5))
        for text in column.synonyms:
            self._add(text, Meaning("column", ref, weight))

    def _values(self, con: duckdb.DuckDBPyConnection, table: str, column: str) -> None:
        found = self.model.column(f"{table}.{column}")
        kind = found[1].type if found else ""
        flag = kind == "boolean" or (kind == "integer" and {*found[1].values} == {"0", "1"})  # type: ignore[index]
        if flag and len(tokens(column)) <= 2:
            # "Active customers", "inactive customers"
            name = split(column.removeprefix("is_").removesuffix("_flag"))
            if len(name) == 1:
                word, ref = name[0], f"{table}.{column}"
                yes, no = ("true", "false") if kind == "boolean" else ("1", "0")
                self.flags.add(word)
                self.values[(word,)].append(Meaning("value", ref, 1, yes))
                for negative in (f"in{word}", f"un{word}", f"non{word}"):
                    self.values[(negative,)].append(Meaning("value", ref, 1, no))
                self.values[("non", word)].append(Meaning("value", ref, 1, no))
        if not found or found[1].distinct > MAX_VALUES or found[1].type != "text":
            return
        rows = con.execute(
            f"SELECT DISTINCT {quote(column)} FROM {quote(table)} WHERE {quote(column)} IS NOT NULL"
        ).fetchall()
        ref = f"{table}.{column}"
        is_label = found[0].label_column == column
        for (value,) in rows:
            words = split(value)
            if words and len(words) <= 8:
                self.values[tuple(words)].append(Meaning("value", ref, 1 + is_label, value))
        if is_label:
            self.names[ref] = sorted(value for (value,) in rows)

    def partial(self, words: list[str]) -> list[Meaning]:
        """Names that contain these words, such as "Embraer" in a longer company name."""
        phrase = " ".join(words)
        found = []
        for ref, names in self.names.items():
            found += [
                Meaning("value", ref, 1, name)
                for name in names
                if re.search(rf"\b{re.escape(phrase)}\b", " ".join(split(name)))
            ]
        return found

    def correct(self, word: str) -> str | None:
        """Repair a typing mistake when exactly one known word is close."""
        if len(word) < 5:
            return None
        cutoff = 0.82 if len(word) < 8 else 0.78
        if any(stem(word) == stem(known) for known in self.vocabulary):
            return None  # another form of a known word, not a mistake
        for words in (self.vocabulary, self.value_words):
            # "Marketing" is not a mistake for "Martin", nor "member" for "remember".
            known = [w for w in words if w[0] == word[0] and abs(len(w) - len(singular(word))) <= 1]
            found = difflib.get_close_matches(singular(word), known, n=1, cutoff=cutoff)
            if found:
                return found[0]
        return None


def split(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())
