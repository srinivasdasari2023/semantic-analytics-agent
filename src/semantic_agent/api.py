"""HTTP API and web page. Data sets live in memory and are gone when the server stops."""

from __future__ import annotations

import secrets
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import Agent, Conversation, about
from .cli import make_planner
from .compiler import QueryError
from .demo import write_demo
from .engine import Engine
from .ingest import SUPPORTED, IngestError
from .planning.rules import suggestions

MAX_DATASETS = 10
MAX_CONVERSATIONS = 200
MAX_UPLOAD = 200 * 1024 * 1024
MAX_FILES = 50
STATIC = Path(__file__).parent / "static"


@dataclass
class Dataset:
    agent: Agent
    lock: threading.Lock = field(default_factory=threading.Lock)
    conversations: OrderedDict[str, Conversation] = field(default_factory=OrderedDict)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    conversation: str = Field("", max_length=64)


class Link(BaseModel):
    table: str
    column: str


def create_app(data: Sequence[Path] = (), *, planner: str = "rules", token: str = "") -> FastAPI:
    app = FastAPI(title="Semantic Analytics Agent", version="0.1.0")
    if not token:
        # Without a token only this computer may use the API, whatever name a web page gives it.
        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
        )
    datasets: OrderedDict[str, Dataset] = OrderedDict()

    def authorised(authorization: Annotated[str, Header()] = "") -> None:
        if token and not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "A valid token is needed.")

    def add(engine: Engine, name: str | None = None) -> dict[str, Any]:
        name = name or secrets.token_urlsafe(16)
        datasets[name] = Dataset(Agent(engine, make_planner(engine, planner)))
        while len(datasets) > MAX_DATASETS:
            oldest = next(k for k in datasets if k != "start")
            del datasets[oldest]
        return overview(name)

    def get(name: str) -> Dataset:
        if name not in datasets:
            raise HTTPException(404, "This data set is no longer open. Please load it again.")
        return datasets[name]

    def overview(name: str) -> dict[str, Any]:
        model = get(name).agent.engine.model
        return {
            "id": name,
            "about": about(model),
            "suggestions": suggestions(model),
            "model": model.model_dump(mode="json"),
        }

    if data:
        add(Engine.from_files(data), "start")

    guard = [Depends(authorised)]

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        policy = "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'"
        return FileResponse(STATIC / "index.html", headers={"Content-Security-Policy": policy})

    @app.get("/app.js", include_in_schema=False)
    def script() -> FileResponse:
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "datasets": len(datasets)}

    @app.post("/datasets", dependencies=guard)
    def upload(files: Annotated[list[UploadFile], File()]) -> dict[str, Any]:
        if len(files) > MAX_FILES:
            raise HTTPException(413, f"At most {MAX_FILES} files can be loaded together.")
        with tempfile.TemporaryDirectory() as folder:
            size = 0
            paths: list[Path] = []
            for number, file in enumerate(files):
                name = Path((file.filename or "data").replace("\\", "/")).name
                if Path(name).suffix.lower() not in SUPPORTED:
                    raise HTTPException(415, f"{name}: this file type is not supported.")
                target = Path(folder) / str(number) / name
                target.parent.mkdir()
                with target.open("wb") as handle:
                    while chunk := file.file.read(1 << 20):
                        size += len(chunk)
                        if size > MAX_UPLOAD:
                            raise HTTPException(413, "The files are larger than 200 MB together.")
                        handle.write(chunk)
                paths.append(target)
            try:
                return add(Engine.from_files(paths))
            except (IngestError, QueryError) as error:
                raise HTTPException(422, str(error).replace(folder, "")) from error

    @app.post("/datasets/demo", dependencies=guard)
    def demo() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as folder:
            write_demo(Path(folder))
            return add(Engine.from_files([Path(folder)]))

    @app.get("/datasets/{name}", dependencies=guard)
    def describe(name: str) -> dict[str, Any]:
        return overview(name)

    @app.get("/datasets/{name}/model.yaml", dependencies=guard)
    def download(name: str) -> PlainTextResponse:
        return PlainTextResponse(get(name).agent.engine.model.to_yaml(), media_type="text/yaml")

    @app.post("/datasets/{name}/links", dependencies=guard)
    def confirm(name: str, link: Link) -> dict[str, Any]:
        """Accept a suggested relationship."""
        dataset = get(name)
        with dataset.lock:
            engine = dataset.agent.engine
            try:
                engine.confirm(link.table, link.column)
            except QueryError as error:
                raise HTTPException(422, str(error)) from error
            dataset.agent = Agent(engine, make_planner(engine, planner))
        return overview(name)

    @app.post("/datasets/{name}/ask", dependencies=guard)
    def ask(name: str, body: Question) -> dict[str, Any]:
        dataset = get(name)
        with dataset.lock:
            conversation = dataset.conversations.setdefault(body.conversation, Conversation())
            while len(dataset.conversations) > MAX_CONVERSATIONS:
                dataset.conversations.popitem(last=False)
            return asdict(dataset.agent.ask(body.question, conversation))

    return app
