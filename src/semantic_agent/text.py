"""Names and words: one place that decides when two names mean the same thing."""

from __future__ import annotations

import re

ABBREVIATIONS = {
    "acct": "account",
    "addr": "address",
    "amt": "amount",
    "avg": "average",
    "bal": "balance",
    "cat": "category",
    "cd": "code",
    "ctry": "country",
    "cust": "customer",
    "dept": "department",
    "desc": "description",
    "disc": "discount",
    "dt": "date",
    "emp": "employee",
    "inv": "invoice",
    "loc": "location",
    "mfg": "manufacturing",
    "mgr": "manager",
    "nbr": "number",
    "num": "number",
    "ord": "order",
    "pct": "percent",
    "prod": "product",
    "purch": "purchase",
    "qty": "quantity",
    "ref": "reference",
    "rev": "revenue",
    "supp": "supplier",
    "tgt": "target",
    "txn": "transaction",
    "vend": "vendor",
    "whse": "warehouse",
    "wh": "warehouse",
    "yr": "year",
}

# Words that mean the same thing in most businesses. The first word is the canonical one.
SYNONYM_GROUPS = [
    ("customer", "client", "buyer", "shopper"),
    ("product", "item", "article", "sku", "material"),
    ("employee", "staff", "rep", "representative", "salesperson", "seller", "salesman"),
    ("supplier", "vendor"),
    ("store", "shop", "outlet", "branch"),
    ("order", "purchase"),
    ("site", "plant", "facility"),
    ("machine", "equipment", "asset"),
]
CANONICAL = {word: group[0] for group in SYNONYM_GROUPS for word in group}

KEY_WORDS = {"id", "key", "code", "no", "number", "sku", "uuid", "guid", "reference"}

_IRREGULAR = {"people": "person", "children": "child", "men": "man", "women": "woman"}
_KEEP_S = {"status", "address", "gas", "bus", "business", "class", "gross", "loss", "process"}
_KEEP_S |= {"sales", "less", "canvas", "analysis", "series", "basis", "miss", "previous", "access"}


def singular(word: str) -> str:
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if len(word) < 4 or word in _KEEP_S or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies"):
        return word[:-1] if len(word) == 4 or word in {"movies", "cookies"} else word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes", "zes")):
        return word[:-2]
    if word == "statuses":
        return "status"
    return word[:-1] if word.endswith("s") else word


def plural(word: str) -> str:
    if word.endswith("sales") or word in {"staff", "series", "equipment", "inventory", "stock"}:
        return word
    if word == "person":
        return "people"
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "ch", "sh", "z")):
        return word + "es"
    return word + "s"


def split_words(name: str) -> list[str]:
    """Split a column or table name: ``CustomerID`` and ``customer_id`` give the same words."""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", name)
    name = name.replace("%", " percent ").replace("#", " number ")
    return re.findall(r"[^\W_]+", name.lower())


def identifier(name: str) -> str:
    """A safe, readable snake_case name for a table or column."""
    words = split_words(name)
    result = "_".join(words) or "column"
    return f"n_{result}" if result[0].isdigit() else result


def tokens(name: str) -> list[str]:
    """Words of a name with abbreviations written out and plurals removed."""
    return [singular(ABBREVIATIONS.get(word, word)) for word in split_words(name)]


def canonical(name: str) -> list[str]:
    return [CANONICAL.get(word, word) for word in tokens(name)]


def stem(word: str) -> str:
    """A rough stem, so that "rented" and "rental" or "rated" and "rating" agree."""
    return re.sub(r"(ings?|ed|ers?|als?|e?s|e)$", "", word) if len(word) > 4 else word


def label(name: str) -> str:
    """``cust_qty`` becomes ``customer quantity``."""
    return " ".join(ABBREVIATIONS.get(word, word) for word in split_words(name))


def join_words(items: list[str], last: str = "and") -> str:
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} {last} {items[-1]}"


def a(word: str) -> str:
    return f"{'an' if word[:1] in 'aeiou' else 'a'} {word}"


def quote(name: str) -> str:
    """Quote an SQL identifier."""
    return '"' + name.replace('"', '""') + '"'
