"""Faults that the evaluation found, kept fixed on a small film rental shop."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from conftest import agent_for, write
from semantic_agent.agent import Conversation, Reply
from semantic_agent.engine import Engine

FILES = {
    "film.csv": (
        "film_id,title,length,rating,rental_rate\n"
        "1,Ember,190,PG-13,2.5\n2,Harbour,90,R,1.5\n3,Lantern,85,R,3\n4,Meadow,120,PG-13,2\n"
    ),
    "category.csv": "category_id,name\n1,Drama\n2,Comedy\n",
    "film_category.csv": "film_id,category_id\n1,1\n2,2\n3,2\n4,1\n",
    "customer.csv": (
        "customer_id,name,active\n"
        "1,Ann Martin,true\n2,Bo Chen,false\n3,Cy Park,true\n4,Di Rao,true\n"
    ),
    "staff.csv": "staff_id,name\n1,Mike Hill\n2,Jon Stone\n",
    "rental.csv": (
        "rental_id,film_id,customer_id,staff_id,rental_date,return_date\n"
        "1,1,1,1,2025-05-01,2025-05-03\n2,2,1,1,2025-05-02,\n3,2,2,2,2025-06-02,2025-06-04\n"
        "4,3,1,1,2025-06-03,\n5,1,3,2,2025-06-05,2025-06-09\n"
    ),
    "payment.csv": (
        "payment_id,rental_id,customer_id,staff_id,amount,payment_date\n"
        "1,1,1,1,2.5,2025-05-01\n2,2,1,1,1.5,2025-05-02\n3,3,2,2,1.5,2025-06-02\n"
        "4,4,1,1,3,2025-06-03\n5,5,3,2,2.5,2025-06-05\n"
    ),
}


@pytest.fixture(scope="module")
def rentals(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    return Engine.from_files([write(tmp_path_factory.mktemp("rentals"), FILES)])


@pytest.fixture
def ask(rentals: Engine) -> Callable[[str], Reply]:
    agent = agent_for(rentals)
    return lambda question: agent.ask(question, Conversation())


@pytest.mark.parametrize(
    ("question", "rows"),
    [
        ("total payments", [[11]]),
        ("how many payments", [[5]]),
        ("payments by staff member", [["Mike Hill", 7], ["Jon Stone", 4]]),
        ("average rental rate by category", [["Comedy", 2.25], ["Drama", 2.25]]),
        ("number of films by film category", [["Comedy", 2], ["Drama", 2]]),
        ("how many films are rated PG-13", [[2]]),
        ("number of inactive customers", [[1]]),
        ("percentage of active customers", [[0.75]]),
        ("longest film", [["Ember", 190]]),
        ("shortest R rated film", [["Lantern", 85]]),
        ("who rented the most films", [["Ann Martin", 3]]),
        ("which customers rented the most films? show me 2", [["Ann Martin", 3]]),
        ("which staff member processed the most rentals", [["Mike Hill", 3]]),
        ("which films were never rented", [["Meadow", 4]]),
        ("films without rentals", [["Meadow", 4]]),
    ],
)
def test_figures(ask: Callable[[str], Reply], question: str, rows: list[list[Any]]) -> None:
    reply = ask(question)
    assert reply.kind == "answer", reply.text
    assert sorted(reply.rows[: len(rows)]) == sorted(rows)


def test_records_with_an_open_date(ask: Callable[[str], Reply]) -> None:
    reply = ask("rentals that have not been returned")
    assert len(reply.rows) == 2
    assert ask("films longer than 180 minutes").rows[0][1] == "Ember"


@pytest.mark.parametrize(
    "question",
    [
        "marketing spend by month",  # not a misspelt "Martin"
        "how many copies of Ember are in stock",
        "payments as a percentage of rental rate",
        "revenue not",
    ],
)
def test_no_figure_is_made_up(ask: Callable[[str], Reply], question: str) -> None:
    assert ask(question).kind == "clarify"
