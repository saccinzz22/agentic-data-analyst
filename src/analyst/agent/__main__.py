"""Run one or more local questions, optionally exporting the last chart as offline HTML."""

import argparse
import json
from dataclasses import asdict, is_dataclass
from pathlib import Path

from analyst.agent.session import Conversations
from analyst.agent.verified import VerifiedAnalyst
from analyst.analysis.charts import render
from analyst.database.connection import Reader
from analyst.llm.client import Client


def serialize(item):
    if is_dataclass(item):
        return asdict(item)
    if hasattr(item, "model_dump"):
        return item.model_dump()
    return str(item)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions", nargs="+")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--verified-only",
        action="store_true",
        help="Never invoke the model, including for uncovered questions.",
    )
    mode.add_argument(
        "--audit",
        action="store_true",
        help="Also check one local model draft against the independent calculation.",
    )
    parser.add_argument("--chart", type=Path, help="New .html file for the final chart")
    args = parser.parse_args()
    client = Client()
    if not client.local:
        parser.error("Only local Ollama is supported.")
    if args.chart and args.chart.suffix.lower() != ".html":
        parser.error("Use an .html chart path.")
    conversation = Conversations(
        VerifiedAnalyst(Reader(), client, audit=args.audit, verified_only=args.verified_only)
    )
    for question in args.questions:
        state = conversation.ask(question, session_id="cli")
        report = {
            k: v
            for k, v in state.items()
            if k
            in {
                "status",
                "message",
                "trace",
                "queries",
                "attempts",
                "latency_ms",
                "evidence",
                "checks",
                "intent",
                "answer",
                "table",
                "comparison",
                "chart",
            }
        }
        print(json.dumps(report, indent=2, default=serialize))
    if args.chart:
        if not state.get("chart"):
            parser.error("No chart available for this answer.")
        html = render(state["chart"], state["table"]).to_html(include_plotlyjs=True, full_html=True)
        args.chart.parent.mkdir(parents=True, exist_ok=True)
        with args.chart.open("x") as file:
            file.write(html)


if __name__ == "__main__":
    main()
