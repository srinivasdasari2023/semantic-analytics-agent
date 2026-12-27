from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from semantic_agent.agent import Agent, Conversation
from semantic_agent.demo import write_demo
from semantic_agent.engine import Engine
from semantic_agent.planning.rules import RulePlanner

SHOP = {
    "customers.csv": (
        "customer_id,name,country\n1,Ann Lee,India\n2,Bo Chen,Japan\n3,Cy Park,India\n"
    ),
    "products.csv": (
        "product_id,product_name,category,unit_cost\n"
        "10,Fan,Air,30\n11,Pump,Water,50\n12,Valve,Water,5\n"
    ),
    "orders.csv": (
        "order_id,customer_id,order_date,freight,status\n"
        "100,1,2024-01-10,10,Shipped\n101,1,2024-02-11,20,Shipped\n"
        "102,2,2024-02-20,30,Cancelled\n103,2,2025-01-05,40,Shipped\n"
    ),
    "order_lines.csv": (
        "order_id,product_id,quantity,unit_price\n"
        "100,10,2,50\n100,11,1,80\n101,10,1,50\n102,11,3,80\n102,12,10,8\n103,10,4,55\n"
    ),
}


def write(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def agent_for(engine: Engine) -> Agent:
    return Agent(engine, RulePlanner(engine.con, engine.model))


@pytest.fixture
def make(tmp_path: Path) -> Callable[[dict[str, str]], Engine]:
    return lambda files: Engine.from_files([write(tmp_path / "data", files)])


@pytest.fixture(scope="session")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    return Engine.from_files([write(tmp_path_factory.mktemp("shop"), SHOP)])


@pytest.fixture(scope="session")
def demo_folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("demo")
    write_demo(folder)
    return folder


@pytest.fixture(scope="session")
def demo(demo_folder: Path) -> Engine:
    return Engine.from_files([demo_folder])


@pytest.fixture
def ask(shop: Engine) -> Callable[..., object]:
    agent, conversation = agent_for(shop), Conversation()
    return lambda question: agent.ask(question, conversation)


@pytest.fixture
def ask_demo(demo: Engine) -> Callable[..., object]:
    agent, conversation = agent_for(demo), Conversation()
    return lambda question: agent.ask(question, conversation)
