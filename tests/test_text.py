from __future__ import annotations

import pytest

from semantic_agent.query import Period, described
from semantic_agent.text import label, plural, singular, stem, tokens


@pytest.mark.parametrize(
    ("one", "many"),
    [("category", "categories"), ("box", "boxes"), ("status", "statuses"), ("person", "people")],
)
def test_plurals(one: str, many: str) -> None:
    assert plural(one) == many
    assert singular(many) == one


def test_names_are_split_and_written_out() -> None:
    assert label("custQty") == "customer quantity"
    assert tokens("OrderLines") == ["order", "line"]
    assert stem("rated") == stem("rating") and stem("rental") == stem("rented")


@pytest.mark.parametrize(
    ("start", "end", "words"),
    [
        (None, None, "all dates"),
        ("2024-01-01", "2024-12-31", "2024"),
        ("2024-04-01", "2024-06-30", "Q2 2024"),
        ("2024-02-01", "2024-02-29", "February 2024"),
        ("2024-02-05", "2024-02-05", "5 February 2024"),
        (None, "2024-02-05", "up to 5 February 2024"),
        ("2024-02-05", None, "from 5 February 2024"),
    ],
)
def test_periods_in_words(start: str | None, end: str | None, words: str) -> None:
    period = Period.model_validate({"start": start, "end": end})
    assert described(period) == words
