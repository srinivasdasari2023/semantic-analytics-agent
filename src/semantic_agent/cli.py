"""Command line: detect a model, ask questions, start the web page, run the evaluation."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .agent import Agent, Conversation, Reply, about
from .answer import bucket, group, number
from .compiler import QueryError
from .engine import Engine
from .ingest import IngestError
from .planning import Planner
from .planning.rules import RulePlanner


def make_planner(engine: Engine, kind: str) -> Planner:
    rules = RulePlanner(engine.con, engine.model)
    if kind == "rules":
        return rules
    from .planning.claude import DEFAULT_MODEL, ClaudePlanner, FallbackPlanner

    model = os.environ.get("SEMANTIC_AGENT_CLAUDE_MODEL", DEFAULT_MODEL)
    return FallbackPlanner(ClaudePlanner(engine, model=model), rules)


def show(reply: Reply, sql: bool = False) -> str:
    lines = [reply.text]
    if reply.rows and (len(reply.rows) > 1 or len(reply.columns) > 2):
        table = [[c["label"] for c in reply.columns]]
        for row in reply.rows[:20]:
            cells = []
            for value, column in zip(row, reply.columns, strict=True):
                if column["kind"] == "time" and value:
                    from datetime import date

                    cells.append(bucket(date.fromisoformat(value), reply.grain))
                elif column["kind"] == "group":
                    cells.append(group(value))
                else:
                    cells.append(number(value, column["unit"]))
            table.append(cells)
        widths = [min(40, max(len(r[i]) for r in table)) for i in range(len(table[0]))]
        lines.append("")
        lines += ["  ".join(c[:40].ljust(w) for c, w in zip(r, widths, strict=True)) for r in table]
        if len(reply.rows) > 20:
            lines.append(f"... {len(reply.rows) - 20} more rows")
    lines += [f"  · {note}" for note in reply.notes]
    if reply.kind == "clarify" and reply.options:
        lines += ["  You could ask:", *(f"    {option}" for option in reply.options)]
    if sql and reply.sql:
        lines += ["", reply.sql, f"Parameters: {reply.params}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="semantic-agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def data_command(name: str, help_text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("data", nargs="+", type=Path, help="files or folders")
        command.add_argument("--model", type=Path, help="use this semantic model (YAML)")
        return command

    detect = data_command("detect", "detect the semantic model of files")
    detect.add_argument("--output", type=Path, help="write the model as YAML")
    detect.add_argument("--diagram", action="store_true", help="print a Mermaid diagram")
    for name, text in (("ask", "answer one question"), ("chat", "ask several questions")):
        command = data_command(name, text)
        command.add_argument("--planner", choices=["rules", "claude"], default="rules")
        command.add_argument("--sql", action="store_true", help="show the SQL that was run")
        if name == "ask":
            command.add_argument("-q", "--question", required=True)
    serve = commands.add_parser("serve", help="start the web page")
    serve.add_argument("data", nargs="*", type=Path, help="files or folders to open first")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--planner", choices=["rules", "claude"], default="rules")
    demo = commands.add_parser("demo-data", help="write the example company's files")
    demo.add_argument("folder", type=Path)
    evaluation = commands.add_parser("evaluate", help="measure detection and answers")
    evaluation.add_argument("--folder", type=Path, default=Path("eval"))
    evaluation.add_argument("--cache", type=Path, default=Path(".cache/eval"))
    evaluation.add_argument("--all", action="store_true", help="list every question")
    evaluation.add_argument("--min-right", type=int, help="fail when fewer questions are right")
    args = parser.parse_args(argv)

    try:
        if args.command == "serve":
            return _serve(args)
        if args.command == "demo-data":
            from .demo import write_demo

            for path in write_demo(args.folder):
                print(path)
            return 0
        if args.command == "evaluate":
            from .evaluate import evaluate, report

            detections, checks = evaluate(args.folder, args.cache)
            print(report(detections, checks, args.all))
            right = sum(c.outcome == "right" for c in checks)
            return 0 if right >= (args.min_right or 0) else 1
        engine = Engine.from_files(args.data, args.model)
        if args.command == "detect":
            _detect(engine, args.output, args.diagram)
            return 0
        agent = Agent(engine, make_planner(engine, args.planner))
        if args.command == "ask":
            reply = agent.ask(args.question)
            print(show(reply, args.sql))
            return 0 if reply.kind in {"answer", "about"} else 1
        _chat(agent, args.sql)
        return 0
    except (IngestError, QueryError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


def _detect(engine: Engine, output: Path | None, diagram: bool) -> None:
    model = engine.model
    if diagram:
        print(model.to_mermaid())
        return
    if output:
        output.write_text(model.to_yaml(), encoding="utf-8")
        print(f"Wrote {output}")
    for table in model.tables:
        key = ", ".join(table.key) or "none found"
        print(f"{table.name}: {table.rows:,} rows, key {key}")
    print("\nLinks")
    for rel in model.relationships:
        state = "" if rel.active else "  (suggestion, not used)"
        print(
            f"  {rel.table}.{rel.column} -> {rel.parent}.{rel.parent_column}"
            f"  {rel.confidence:.2f}  {rel.evidence}{state}"
        )
    print("\nMetrics")
    for metric in model.metrics:
        print(f"  {metric.name}: {metric.label} [{metric.agg}] {metric.reason}")
    if model.notes:
        print("\nWhile reading the files")
        for note in model.notes:
            print(f"  {note}")


def _chat(agent: Agent, sql: bool) -> None:
    print(about(agent.engine.model))
    print("Type a question, or an empty line to stop.")
    conversation = Conversation()
    while True:
        try:
            question = input("\n> ").strip()
        except EOFError:
            return
        if not question:
            return
        print(show(agent.ask(question, conversation), sql))


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app

    token = os.environ.get("SEMANTIC_AGENT_TOKEN", "")
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not token:
        print(
            "Error: set SEMANTIC_AGENT_TOKEN before opening the page to other computers.",
            file=sys.stderr,
        )
        return 2
    app = create_app(args.data, planner=args.planner, token=token)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
