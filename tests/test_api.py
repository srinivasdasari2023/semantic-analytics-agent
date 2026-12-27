from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import SHOP
from semantic_agent import api
from semantic_agent.api import create_app


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def upload(client: TestClient, files: dict[str, str], **extra: Any) -> Any:
    return client.post(
        "/datasets", files=[("files", (n, t.encode())) for n, t in files.items()], **extra
    )


def test_upload_and_ask(client: TestClient) -> None:
    data = upload(client, SHOP).json()
    assert "customers (3)" in data["about"] and data["suggestions"]
    url = f"/datasets/{data['id']}"
    first = client.post(f"{url}/ask", json={"question": "revenue in 2024", "conversation": "a"})
    assert first.json()["rows"] == [[550]]
    follow = {"question": "what about 2025", "conversation": "a"}
    assert client.post(f"{url}/ask", json=follow).json()["rows"] == [[220]]
    assert client.get(url).json()["model"]["primary_metric"] == "order_lines.revenue"
    assert "order_lines" in client.get(f"{url}/model.yaml").text


def test_page_allows_only_its_own_scripts(client: TestClient) -> None:
    page = client.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "<script src=" in page.text and client.get("/app.js").status_code == 200
    assert client.get("/health").json()["status"] == "ok"


def test_example_data(client: TestClient) -> None:
    assert len(client.post("/datasets/demo").json()["model"]["tables"]) == 9


def test_bad_requests(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert upload(client, {"a.exe": "x"}).status_code == 415
    assert upload(client, {"a.json": "{oops"}).status_code == 422
    assert upload(client, {f"{n}.csv": "a,b\n1,2\n" for n in range(51)}).status_code == 413
    monkeypatch.setattr(api, "MAX_UPLOAD", 10)
    assert upload(client, SHOP).status_code == 413
    assert client.get("/datasets/nothing").status_code == 404
    assert client.get("/health", headers={"host": "evil.example"}).status_code == 400


def test_a_file_name_cannot_leave_the_upload_folder(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "x.csv"
    assert upload(client, {f"../../../..{target}": SHOP["orders.csv"]}).status_code == 200
    assert not target.exists()


def test_token(tmp_path: Path) -> None:
    client = TestClient(create_app(token="secret"))  # noqa: S106
    assert upload(client, SHOP).status_code == 401
    right = {"Authorization": "Bearer secret"}
    assert upload(client, SHOP, headers=right).status_code == 200


def test_old_data_sets_are_dropped(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_DATASETS", 1)
    first = upload(client, {"a.csv": "a,b\n1,2\n"}).json()["id"]
    upload(client, {"a.csv": "a,b\n1,2\n"})
    assert client.get(f"/datasets/{first}").status_code == 404


def test_suggested_link_can_be_accepted(client: TestClient) -> None:
    ships = "\n".join(f"{i},{i % 3 + 1},5" for i in range(1, 31))
    files = {
        "shippers.csv": "shipper_id,company_name\n1,Fast\n2,Slow\n3,Sea\n",
        "orders.csv": f"order_id,ship_via,freight\n{ships}\n",
    }
    data = upload(client, files).json()
    [link] = data["model"]["relationships"]
    assert not link["active"]
    url = f"/datasets/{data['id']}"
    changed = client.post(f"{url}/links", json={"table": "orders", "column": "ship_via"}).json()
    assert changed["model"]["relationships"][0]["active"]
    reply = client.post(f"{url}/ask", json={"question": "freight by shipper"}).json()
    assert sorted(r[1] for r in reply["rows"]) == [50, 50, 50]
    again = client.post(f"{url}/links", json={"table": "orders", "column": "ship_via"})
    assert again.status_code == 422
