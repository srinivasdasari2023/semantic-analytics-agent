"""The chat agent: understand the question, check it, calculate, explain."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .answer import write
from .compiler import QueryError
from .engine import Engine, iso
from .model import Role, SemanticModel
from .planning import Plan, Planner, Turn
from .planning.rules import suggestions
from .query import SemanticQuery
from .text import join_words, label

MAX_HISTORY = 6


@dataclass
class Reply:
    """What the person sees, and how it was worked out."""

    kind: str  # answer, clarify, about, error
    text: str
    notes: list[str] = field(default_factory=list)
    columns: list[dict[str, str]] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    chart: str | None = None
    grain: str | None = None
    sql: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    query: dict[str, Any] | None = None
    options: list[str] = field(default_factory=list)
    planner: str = ""


@dataclass
class Conversation:
    turns: list[Turn] = field(default_factory=list)
    choices: dict[str, SemanticQuery] = field(default_factory=dict)


class Agent:
    def __init__(self, engine: Engine, planner: Planner) -> None:
        self.engine = engine
        self.planner = planner

    def ask(self, question: str, conversation: Conversation | None = None) -> Reply:
        conversation = conversation if conversation is not None else Conversation()
        chosen = conversation.choices.get(question.strip().lower())
        plan = (
            Plan("query", query=chosen)
            if chosen
            else self.planner.plan(question, conversation.turns[-MAX_HISTORY:])
        )
        conversation.choices = {k.lower(): v for k, v in plan.choices.items()}
        reply = self._reply(question, plan, conversation)
        reply.planner = "choice" if chosen else self.planner.name
        return reply

    def _reply(self, question: str, plan: Plan, conversation: Conversation) -> Reply:
        model = self.engine.model
        if plan.kind == "about":
            return Reply("about", about(model), options=suggestions(model))
        if plan.kind == "chat":
            return Reply("about", plan.message, options=suggestions(model))
        if plan.kind == "clarify" or plan.query is None:
            options = list(plan.choices) or suggestions(model)[:3]
            return Reply("clarify", plan.message, notes=plan.notes, options=options)
        try:
            result = self.engine.run(plan.query)
        except QueryError as error:
            return Reply("clarify", str(error), notes=plan.notes, options=suggestions(model)[:3])
        answer = write(result, model)
        conversation.turns.append(Turn(question, plan.query))
        return Reply(
            kind="answer",
            text=answer.text,
            notes=[*plan.notes, *answer.notes, *_doubts(model, plan.query)],
            columns=[
                {"name": c.name, "label": c.label, "kind": c.kind, "unit": c.unit}
                for c in result.columns
            ],
            rows=[[iso(v) for v in row] for row in result.rows],
            chart=answer.chart,
            grain=plan.query.grain,
            sql=result.sql,
            params={k: iso(v) for k, v in result.params.items()},
            query=plan.query.model_dump(mode="json", exclude_defaults=True),
        )


def _doubts(model: SemanticModel, query: SemanticQuery) -> list[str]:
    """Say so when a figure rests on something that was calculated or assumed."""
    notes = []
    for ref in query.metrics:
        metric = model.metric(ref.name)
        if metric and (metric.factors or metric.parts or metric.confidence <= 0.5):
            notes.append(f"{metric.label.capitalize()} is {metric.reason}.")
    return notes


def about(model: SemanticModel) -> str:
    tables = [f"{t.entities} ({t.rows:,})" for t in model.tables]
    metrics = list(dict.fromkeys(m.label for m in model.metrics if m.agg != "count"))
    groups = [
        t.entity if c.name == t.label_column else label(c.name)
        for t in model.tables
        for c in t.columns
        if c.role is Role.DIMENSION
    ]
    dates = [
        (c.first, c.last)
        for t in model.tables
        for c in t.columns
        if t.default_time == f"{t.name}.{c.name}" and c.first and c.last
    ]
    text = f"This data has {join_words(tables)}."
    if metrics:
        text += f" You can ask for {join_words(metrics[:12])}"
        text += f", split by {join_words(list(dict.fromkeys(groups))[:12])}." if groups else "."
    if dates:
        text += f" Dates run from {min(d[0] for d in dates)} to {max(d[1] for d in dates)}."
    return text
