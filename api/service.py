"""Bounded process-local context. No graph objects or unverified rows go over HTTP."""

from contextlib import contextmanager
from dataclasses import asdict
from decimal import Decimal
from threading import Lock
from time import perf_counter
from uuid import uuid4

from fastapi import HTTPException

from analyst.agent.session import Conversations
from analyst.analysis.charts import choose_chart, render
from analyst.analysis.verification import sources
from analyst.llm.client import Client
from api import gemini
from api.models import Analyse, Evidence, Grid, Overview, Result, Usage
from insights.agent import Analyst


def grid(table):
    return Grid(
        columns=list(table.columns),
        rows=[[float(v) if isinstance(v, Decimal) else v for v in row] for row in table.rows],
    )


def chart_for(s, pref, warnings):
    spec = s.get("chart")
    if pref == "none" or not s.get("table"):
        return None
    if pref in (None, "auto"):
        return spec
    try:
        if "comparison" in s:
            if pref not in ("bar", "table"):
                raise ValueError("Use a bar chart or table to compare these years.")
            spec = spec.model_copy(
                update={"kind": pref, "horizontal": pref == "bar" and spec.horizontal}
            )
        else:
            spec = choose_chart(s["intent"], s["table"], pref)
        if spec is None and pref == "table":
            return None
        if spec is None:
            raise ValueError("A chart needs a breakdown with multiple values.")
        render(spec, s["table"])
        return spec
    except ValueError:
        warnings.append(
            "The requested chart is unsuitable for this result. The data table remains available."
        )
        return None


class Service:
    def __init__(self, db, client_factory=Client):
        self.db = db
        self.make_client = client_factory
        self.verified = Analyst(db, client_factory(), verified_only=True)
        self.chat = Conversations(self.verified, capacity=32)
        self.lock = Lock()

    @contextmanager
    def exclusive(self):
        if not self.lock.acquire(timeout=3):
            raise HTTPException(503, "Analyst is busy. Retry shortly.")
        try:
            yield
        finally:
            self.lock.release()

    def reset(self, session_id):
        with self.exclusive():
            self.chat.reset(session_id)
            self.chat.reset("gemini:" + session_id)

    def analyse(self, req: Analyse, request_id):
        start = perf_counter()
        session = req.session_id or uuid4().hex
        context_id = session
        with self.exclusive():
            agent = self.verified
            if req.mode == "gemini":
                if gemini.configuration() != "configured":
                    raise HTTPException(503, "Gemini requires a key and a zero spending cap.")
                # Local questions must never be sent to a hosted provider via a follow-up.
                context_id = "gemini:" + session
                agent = gemini.GeminiAnalyst(self.db, self.make_client())
            elif req.mode == "audit":
                client = self.make_client()
                client.timeout = min(client.timeout, 60)
                agent = Analyst(self.db, client, audit=True)
            self.chat.agent = agent
            try:
                s = self.chat.ask(req.question, context_id)
            finally:
                self.chat.agent = self.verified
        attempts = s["attempts"]
        usage = Usage(
            **{name: sum(getattr(a.usage, name) for a in attempts) for name in Usage.model_fields}
        )
        SQL = []
        tables = set()
        for a in attempts:
            if a.status in ("executed", "truncated"):
                from analyst.guardrails.sql_validator import validate

                SQL.append(validate(a.sql))
                tables.update(sources(SQL[-1]))
        items = s.get("comparison") or ([s] if s.get("answer") else [])
        evidence = []
        findings = []
        assumptions = []
        warnings = []
        if req.mode == "gemini" and attempts:
            if attempts[-1].status == "model_error":
                warnings.append(attempts[-1].error)
            if "local_fallback" in s["trace"]:
                warnings.append(
                    "Gemini did not supply a usable draft. Only local evidence was used."
                )
            elif "withhold" in s["trace"]:
                warnings.append("Gemini could not establish a consistent, complete answer.")
            elif "correct_sql" in s["trace"]:
                warnings.append("Gemini supplied a corrected query after the first review.")
        for item in items:
            e, answer = item["evidence"], item["answer"]
            tables.update(answer.source_tables)
            if "scope_checked" not in s["trace"]:
                SQL.append(e.executed_sql)
            table = s["table"]
            findings.extend([answer.answer] if len(items) > 1 else answer.findings)
            assumptions.extend(answer.assumptions)
            warnings.extend(answer.limitations)
            evidence.append(
                Evidence(
                    sql=e.executed_sql,
                    components=grid(e),
                    formula=table.formula,
                    sources=[list(c.evidence_rows) for c in answer.claims],
                    claims=[asdict(c) for c in answer.claims],
                    duration_ms=round(e.elapsed_ms, 2),
                )
            )
        chart = chart_for(s, req.chart_preference, warnings)
        db_ms = sum(a.sql_ms or 0 for a in attempts)
        if s["queries"] and evidence and "scope_checked" not in s["trace"]:
            db_ms += sum(e.duration_ms for e in evidence)
        if not s["queries"] and evidence:
            assumptions.append("Reused previously verified evidence from this session.")
        if s["status"] in {"model_error", "query_error", "rejected"}:
            message = "The local SQL draft failed. No verified answer was available."
        else:
            message = s["message"]
        return Result(
            request_id=request_id,
            session_id=session,
            status=s["status"],
            answer=message,
            insights=findings,
            assumptions=list(dict.fromkeys(assumptions)),
            limitations=list(dict.fromkeys(warnings)),
            evidence=evidence,
            sql=SQL,
            source_tables=sorted(tables),
            results=grid(s["table"]) if items else None,
            chart=chart,
            trace=s["trace"],
            checks=s.get("checks", []),
            usage=usage,
            retries=max(0, usage.calls - 1),
            queries=s["queries"],
            sql_ms=round(db_ms, 2),
            latency_ms=round(1000 * (perf_counter() - start), 2),
            model=(gemini.MODEL if req.mode == "gemini" else agent.client.model)
            if usage.calls
            else "deterministic",
        )

    def overview(self):
        questions = {
            "orders": "How many orders were placed across all statuses?",
            "people": "How many unique customers placed orders?",
            "revenue": "Total item revenue",
            "aov": "Average order value",
            "late": "Late delivery rate",
            "duration": "Average delivery duration in days",
            "on_time": "What was the on-time delivery rate?",
            "monthly": "Monthly delivered item revenue in 2017",
            "categories": "Top 8 English product categories by revenue",
        }
        states = {key: self.verified.run(q) for key, q in questions.items()}
        if any(s["status"] != "verified" for s in states.values()):
            raise HTTPException(503, "The full overview could not be verified.")
        return Overview(
            metrics={
                key: v["table"].rows[0][-1] for key, v in states.items() if not v["intent"].group
            },
            monthly=grid(states["monthly"]["table"]),
            categories=grid(states["categories"]["table"]),
            sql_ms=round(sum(s["evidence"].elapsed_ms for s in states.values()), 2),
            query_count=sum(s["queries"] for s in states.values()),
            sql=[s["evidence"].executed_sql for s in states.values()],
        )
