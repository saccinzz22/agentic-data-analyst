"""Bounded local follow-ups. Keep only verified evidence, never raw provider messages."""

import re
from calendar import month_abbr
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, replace

from analyst.agent.planning import plan_question
from analyst.agent.verified import VerifiedAnalyst
from analyst.analysis.answers import Answer
from analyst.analysis.calculations import Table
from analyst.analysis.charts import ChartSpec, choose_chart, render
from analyst.analysis.intent import Intent, Unclear, interpret
from analyst.database.connection import Result


@dataclass(frozen=True)
class Turn:
    question: str
    intent: Intent
    answer: Answer
    evidence: Result
    table: Table


class Conversations:
    """Two recent turns per session with least-recently-used eviction."""

    def __init__(self, agent: VerifiedAnalyst, capacity: int = 32):
        if not 1 <= capacity <= 128:
            raise ValueError("Invalid session capacity")
        self.agent = agent
        self.capacity = capacity
        self.history = OrderedDict()

    def reset(self, session_id):
        self.history.pop(session_id, None)

    @staticmethod
    def clarification(message):
        return dict(
            status="clarify", message=message, queries=0, attempts=[], trace=["context", "finish"]
        )

    def ask(self, question: str, session_id: str | None = None):
        text = question.strip()
        recent = self.history.get(session_id, ()) if session_id else ()
        if recent:
            self.history.move_to_end(session_id)
        year = re.fullmatch(
            r"(?:what about|how about|and|same for|now for)\s+(?:in )?((?:19|20)\d\d)[?.!]?",
            text,
            re.I,
        )
        chart = re.fullmatch(
            r"(?:(?:show|plot|display|make|draw)(?: me)?\s+)?(?:(?:the )?(comparison|it|that|this|results?)\s+)?(?:as |in )?(?:a )?(bar|line|table|donut|histogram|scatter)(?: chart| plot| graph)?[?.!]?",
            text,
            re.I,
        )
        comparison = re.fullmatch(
            r"(?:show (?:the )?comparison|compare (?:them|both|the two years))[?.!]?", text, re.I
        )
        if (year or chart or comparison) and not recent:
            return self.clarification("Ask a business question first in this session.")
        if comparison or chart and (chart[1] or "").lower() == "comparison":
            return self.compare(recent, chart[2].lower() if chart else "bar")
        if chart:
            turn = recent[-1]
            try:
                spec = choose_chart(turn.intent, turn.table, chart[2].lower())
                if spec is None:
                    return self.clarification(
                        "This result is a single value. Ask for a breakdown first."
                    )
                render(spec, turn.table)
            except ValueError as exc:
                return self.clarification(str(exc))
            return dict(
                status="verified",
                message=turn.answer.answer,
                answer=turn.answer,
                table=turn.table,
                chart=spec,
                intent=turn.intent,
                evidence=deepcopy(turn.evidence),
                queries=0,
                attempts=[],
                trace=["reuse_evidence", "chart", "finish"],
            )
        if year:
            previous = recent[-1]
            if len(previous.intent.years) > 1 or previous.intent.cohort:
                return self.clarification("Which comparison period should change?")
            text = (
                re.sub(r"\b(?:19|20)\d{2}\b", year[1], previous.question)
                if previous.intent.years
                else previous.question.rstrip("?.!") + " in " + year[1]
            )
        result = self.agent.run(text)
        if session_id and result["status"] == "verified":
            turn = Turn(
                text,
                result["intent"],
                result["answer"],
                deepcopy(result["evidence"]),
                result["table"],
            )
            self.history[session_id] = (*recent[-1:], turn)
            self.history.move_to_end(session_id)
            if len(self.history) > self.capacity:
                self.history.popitem(last=False)
        if year:
            result["trace"].insert(0, "resolve_period")
        return result

    def compare(self, recent, kind):
        if len(recent) != 2 or kind not in ("bar", "table"):
            return self.clarification(
                "Use two matching yearly questions and request a bar chart or table."
            )
        first, second = recent
        a, b = first.intent, second.intent
        if (
            len(a.years) != 1
            or len(b.years) != 1
            or a.years == b.years
            or replace(a, years=b.years) != b
            or a.metric == "growth"
        ):
            return self.clarification(
                "Compare the same metric, grouping and filters for two different years."
            )
        queries = 0
        note = "The same calendar months are shown in both years."
        if set(a.years + b.years) != {2017, 2018}:
            return self.clarification("Only the two comparable purchase years are supported.")
        if a.months and max(a.months) > 7:
            return self.clarification("Use January through July for comparable coverage.")
        if not a.months:
            if self.agent.limits.queries < 2:
                return self.clarification(
                    "Two evidence queries are needed for comparable calendar windows."
                )
            # Do not compare a complete year with the snapshot's partial final year.
            local = VerifiedAnalyst(
                self.agent.db, self.agent.client, limits=self.agent.limits, verified_only=True
            )
            refreshed = []
            for turn in recent:
                prompt = re.sub(r"\b(?:19|20)\d{2}\b", r"January through July \g<0>", turn.question)
                # Keep the alignment pass on the one-query path even for unusual wording.
                try:
                    aligned = interpret(prompt, plan_question(prompt))
                except Unclear:
                    aligned = None
                if aligned != replace(turn.intent, months=tuple(range(1, 8))):
                    return {
                        **self.clarification("Specify the same months in both questions."),
                        "queries": queries,
                    }
                state = local.run(prompt)
                queries += state["queries"]
                if state["status"] != "verified" or state["intent"] != replace(
                    turn.intent, months=tuple(range(1, 8))
                ):
                    return {
                        **self.clarification("The common period could not be verified."),
                        "queries": queries,
                    }
                refreshed.append(
                    Turn(
                        prompt, state["intent"], state["answer"], state["evidence"], state["table"]
                    )
                )
            recent = refreshed
            note = (
                "Both years use January through July because coverage ends during the second year."
            )
        rows = []
        links = []
        offset = 0
        for turn in recent:
            for row, source in zip(turn.table.rows, turn.table.sources, strict=True):
                year = str(turn.intent.years[0])
                label = row[0] if turn.intent.group else year
                if turn.intent.group == "month":
                    label = label[-2:]
                rows.append((label, row[-1], year))
                links.append(tuple(offset + i for i in source))
            offset += len(turn.evidence.rows)
        subtitle = "Olist · Purchase date"
        if a.state:
            subtitle += " · Customer state " + a.state
        if a.limit:
            selection = ("Bottom " if a.ascending else "Top ") + str(a.limit)
            subtitle += (
                f" · {selection} per year. A blank means the group was outside that selection."
            )
            note += " " + subtitle
        table = Table(("label", "value", "year"), tuple(rows), tuple(links), first.table.formula)
        window = "January–July" if queries else ", ".join(month_abbr[m] for m in a.months)
        chart = ChartSpec(
            kind=kind,
            title=a.label + " · " + window,
            subtitle=subtitle,
            x="label",
            y="value",
            group="year" if a.group else None,
            horizontal=kind == "bar" and bool(a.group) and a.group != "month",
            x_label=(a.group or "Year").replace("_", " ").title(),
            y_label=a.label,
            format=a.unit,
        )
        try:
            render(chart, table)
        except ValueError as exc:
            return {**self.clarification(str(exc)), "queries": queries}
        return dict(
            status="verified",
            message=note,
            chart=chart,
            table=table,
            queries=queries,
            trace=["resolve_comparison", "align_periods", "chart", "finish"],
            attempts=[],
            comparison=[{"answer": t.answer, "evidence": deepcopy(t.evidence)} for t in recent],
        )
