"""The Claude planner against a stand-in for the API. No real request is made."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from semantic_agent.agent import Agent
from semantic_agent.engine import Engine
from semantic_agent.planning import Turn
from semantic_agent.planning.claude import (
    ClaudePlanner,
    FallbackPlanner,
    PlannerUnavailable,
    catalogue,
    reply_schema,
)
from semantic_agent.planning.rules import RulePlanner
from semantic_agent.query import SemanticQuery


def body(outcome: str = "query", message: str = "", **query: Any) -> dict[str, Any]:
    full = SemanticQuery.model_validate(query).model_dump(mode="json") if query else None
    return {"outcome": outcome, "message": message, "query": full}


def planner(engine: Engine, *replies: Any) -> tuple[ClaudePlanner, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []
    waiting = list(replies)

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        reply = waiting.pop(0)
        if isinstance(reply, int):
            error = {"type": "error", "error": {"type": "api_error", "message": "no"}}
            return httpx2.Response(reply, json=error)
        stop = "end_turn"
        if isinstance(reply, str):
            stop, reply = reply, {}
        message = {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
            "content": [{"type": "text", "text": json.dumps(reply)}], "stop_reason": stop,
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
        }  # fmt: skip
        return httpx2.Response(200, json=message)

    client = anthropic.Anthropic(
        api_key="test",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handle)),
    )
    return ClaudePlanner(engine, client), sent


REVENUE = [{"name": "order_lines.revenue"}]


def test_a_good_query_is_run(shop: Engine) -> None:
    wanted = body(
        metrics=REVENUE, filters=[{"field": "customers.country", "op": "=", "values": ["india"]}]
    )
    claude, sent = planner(shop, wanted)
    reply = Agent(shop, claude).ask("How much did we sell to Indian clients?")
    assert reply.rows == [[230]] and reply.planner == "claude"
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    assert sent[0]["fallbacks"] == "default"


def test_figures_and_names_of_people_are_not_sent(shop: Engine) -> None:
    text = catalogue(shop.model)
    assert "Ann Lee" not in text and "India" in text
    claude, sent = planner(shop, body(metrics=REVENUE), body(metrics=REVENUE))
    history = [Turn("revenue", SemanticQuery(metrics=REVENUE))]  # type: ignore[arg-type]
    claude.plan("and in 2024?", history)
    assert "770" not in json.dumps(sent)


def test_a_refused_query_is_corrected_once(shop: Engine) -> None:
    bad = body(metrics=[{"name": "orders.freight"}], group_by=["products.category"])
    claude, sent = planner(shop, bad, body(metrics=REVENUE, group_by=["products.category"]))
    assert claude.plan("sales by category", []).kind == "query"
    assert "was refused" in sent[1]["messages"][-1]["content"]
    claude, _ = planner(shop, bad, bad)
    assert claude.plan("freight by category", []).kind == "clarify"


def test_unknown_values_are_refused(shop: Engine) -> None:
    wrong = body(
        metrics=REVENUE, filters=[{"field": "customers.country", "op": "=", "values": ["Narnia"]}]
    )
    claude, _ = planner(shop, wrong, body("clarify", "Which country?"))
    plan = claude.plan("sales in Narnia", [])
    assert (plan.kind, plan.message) == ("clarify", "Which country?")


def test_two_paths_become_a_choice(demo: Engine) -> None:
    claude, _ = planner(demo, body(metrics=REVENUE, group_by=["regions.region"]))
    assert set(claude.plan("revenue by region", []).choices) == {"by customer", "by sales rep"}


@pytest.mark.parametrize("failure", [401, 429, 500, "refusal", "max_tokens", {"wrong": 1}])
def test_the_rules_take_over_when_claude_fails(shop: Engine, failure: Any) -> None:
    claude, _ = planner(shop, failure)
    both = FallbackPlanner(claude, RulePlanner(shop.con, shop.model))
    reply = Agent(shop, both).ask("total revenue")
    assert reply.rows == [[770]] and reply.planner == "rules"
    assert any("built-in rules" in n for n in reply.notes)


def test_no_sign_in_is_reported(
    shop: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(PlannerUnavailable):
        ClaudePlanner(shop).plan("total revenue", [])


def test_every_property_is_required() -> None:
    query = reply_schema()["$defs"]["SemanticQuery"]
    assert set(query["required"]) == set(query["properties"])
