"""Planners turn a question into a SemanticQuery. They never write SQL or see result rows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from ..query import SemanticQuery

__all__ = ["Plan", "Planner", "Turn"]


@dataclass
class Plan:
    kind: Literal["query", "clarify", "about", "chat"]
    query: SemanticQuery | None = None
    message: str = ""
    choices: dict[str, SemanticQuery] = field(default_factory=dict)  # answers to a question back
    notes: list[str] = field(default_factory=list)


@dataclass
class Turn:
    """An earlier question and how it was understood."""

    question: str
    query: SemanticQuery


class Planner(Protocol):
    name: str

    def plan(self, question: str, history: list[Turn]) -> Plan: ...
