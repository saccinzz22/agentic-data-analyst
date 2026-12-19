"""Single analytical agent. Every path ends after a bounded number of generations."""

import hashlib
import os
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.exc import SQLAlchemyError

from analyst.agent.planning import Plan, inspect_schema, plan_question
from analyst.agent.prompts import system_prompt, user_prompt
from analyst.database.connection import QueryFailure, Reader, Result
from analyst.guardrails.sql_validator import RejectedSQL, validate
from analyst.llm.client import Client, Generation, ModelError, Usage


@dataclass(frozen=True)
class Limits:
    corrections: int = 2
    queries: int = 3

    def __post_init__(self):
        if not 0 <= self.corrections <= 2 or not 1 <= self.queries <= 3:
            raise ValueError("Require 0–2 corrections and 1–3 SQL attempts")

    @classmethod
    def configured(cls):
        return cls(int(os.getenv("MAX_CORRECTIONS", "2")), int(os.getenv("MAX_SQL_QUERIES", "3")))


@dataclass(frozen=True)
class Attempt:
    sql: str = ""
    usage: Usage = field(default_factory=Usage)
    status: str = "generated"
    error: str = ""
    recoverable: bool = False
    attempted: bool = False
    sql_ms: float | None = None
    elapsed_ms: float = 0.0


class State(TypedDict, total=False):
    question: str
    plan: Plan
    schema: str
    status: str
    message: str
    attempts: list[Attempt]
    trace: list[str]
    generation: Generation | None
    result: Result | None
    started: float
    prompt_hash: str
    latency_ms: float


# Only fixed hints and a numeric statement position may accompany a database failure.
HINTS = {
    "42P01": "A table name or alias is missing or out of scope. Join the required tables and use only visible aliases.",
    "42702": "Ambiguous column. Qualify shared names with their table aliases everywhere.",
    "42703": "Column unavailable. Check its source table and project it from any intervening CTE.",
    "42803": "Invalid aggregation. Group all nonaggregated columns. Separate aggregate levels in subqueries.",
    "42883": "Unknown function or incompatible arguments. Check PostgreSQL types and casts.",
    "42804": "Type mismatch. Cast inputs to compatible PostgreSQL types.",
    "42601": "Syntax error. Simplify the SELECT and verify parentheses and clauses.",
    "22012": "Division by zero. Protect the denominator with NULLIF.",
    "22P02": "Invalid cast. Use a compatible type.",
    "22007": "Invalid date or time format. Use ISO calendar dates.",
    "42P20": "Invalid window function placement. Calculate the window in a subquery.",
    "42P10": "Invalid column reference. Verify that expressions are available in this SELECT.",
}


def feedback(error: QueryFailure, sql: str) -> str:
    hint = HINTS.get(error.code)
    if not hint:
        return "Database refused or could not complete this request."
    location = ""
    if str(error.position).isdigit():
        # Error positions include the outer result-limit wrapper.
        index = int(error.position) - 1 - len("SELECT * FROM (")
        if 0 <= index < len(sql):
            location = f" Near character {index + 1} of the rendered SQL."
    return f"PostgreSQL {error.code}. {hint}{location}"


class Analyst:
    def __init__(self, db: Reader, client: Client, limits: Limits | None = None):
        self.db = db
        self.client = client
        self.limits = limits or Limits.configured()
        self.graph = self.build_graph()

    def build_graph(self):
        graph = StateGraph(State)
        for name in ("plan", "inspect", "generate", "validate_sql", "execute", "finish"):
            graph.add_node(name, getattr(self, name))
        graph.add_edge(START, "plan")
        graph.add_conditional_edges(
            "plan", lambda s: "inspect" if s["status"] == "planned" else "finish"
        )
        graph.add_conditional_edges(
            "inspect", lambda s: "generate" if s["status"] == "ready" else "finish"
        )
        graph.add_conditional_edges(
            "generate", lambda s: "validate_sql" if s["generation"] else "finish"
        )
        graph.add_conditional_edges("validate_sql", self.route)
        graph.add_conditional_edges("execute", self.route)
        graph.add_edge("finish", END)
        return graph.compile()

    def run(self, question: str) -> State:
        return self.graph.invoke(
            {
                "question": question,
                "started": perf_counter(),
                "attempts": [],
                "trace": [],
                "result": None,
            },
            config={"recursion_limit": 20},
        )

    def plan(self, s: State):
        plan = plan_question(s["question"])
        return dict(plan=plan, status=plan.status, message=plan.message, trace=["plan"])

    def inspect(self, s: State):
        try:
            schema = inspect_schema(self.db, s["plan"].tables)
        except (SQLAlchemyError, ValueError, RuntimeError):
            return dict(
                status="unavailable",
                message="Required schema could not be verified.",
                trace=[*s["trace"], "inspect_failed"],
            )
        prompt = system_prompt(s["plan"], schema)
        return dict(
            schema=schema,
            prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
            status="ready",
            trace=[*s["trace"], "list_tables", "inspect_schema"],
        )

    def generate(self, s: State):
        attempts = s["attempts"]
        previous = attempts[-1] if attempts else Attempt()
        prompt = user_prompt(s["question"], previous.sql, previous.error)
        usage = Usage()
        generation = None
        try:
            remaining = self.client.max_calls - sum(a.usage.calls for a in attempts)
            generation = self.client.generate(
                system_prompt(s["plan"], s["schema"]), prompt, usage, remaining=remaining
            )
            draft = Attempt(sql=generation.sql, usage=usage)
        except ModelError as exc:
            draft = Attempt(status="model_error", error=str(exc), usage=usage)
        draft = replace(draft, elapsed_ms=self.elapsed(s))
        return dict(
            generation=generation,
            attempts=[*attempts, draft],
            status=draft.status,
            trace=[*s["trace"], "correct_sql" if attempts else "generate_sql"],
        )

    @staticmethod
    def elapsed(s: State):
        return round((perf_counter() - s["started"]) * 1000, 2)

    def update(self, s: State, stage: str, **kwargs):
        last = replace(s["attempts"][-1], elapsed_ms=self.elapsed(s), **kwargs)
        return dict(
            status=last.status, attempts=[*s["attempts"][:-1], last], trace=[*s["trace"], stage]
        )

    def validate_sql(self, s: State):
        try:
            validate(s["attempts"][-1].sql)
        except RejectedSQL as exc:
            return self.update(
                s, "validation_failed", status="rejected", error=str(exc), recoverable=True
            )
        return self.update(s, "validated", status="validated")

    def execute(self, s: State):
        sql = s["attempts"][-1].sql
        try:
            result = self.db.execute(sql)
        except QueryFailure as exc:
            return self.update(
                s,
                "execution_failed",
                status="query_error",
                attempted=True,
                recoverable=exc.code in HINTS,
                error=feedback(exc, validate(sql)),
                sql_ms=round(exc.elapsed_ms, 2),
            )
        return {
            **self.update(
                s,
                "executed",
                status="truncated" if result.truncated else "executed",
                attempted=True,
                sql_ms=round(result.elapsed_ms, 2),
            ),
            "result": result,
        }

    def route(self, s: State):
        if s["status"] == "validated":
            return "execute"
        attempts = s["attempts"]
        if (
            attempts[-1].recoverable
            and len(attempts) <= self.limits.corrections
            and sum(a.attempted for a in attempts) < self.limits.queries
            and sum(a.usage.calls for a in attempts) < self.client.max_calls
            and self.client.calls < self.client.call_limit
        ):
            return "generate"
        return "finish"

    def finish(self, s: State):
        attempts = s["attempts"]
        message = s["message"]
        if attempts:
            last = attempts[-1]
            if last.recoverable:
                message = "Correction budget exhausted. " + last.error
            elif last.error:
                message = last.error
            elif s["status"] == "truncated":
                message = "Result exceeds the row limit. Narrow the question."
            else:
                message = "SQL executed. Business correctness has not been verified."
        return dict(message=message, trace=[*s["trace"], "finish"], latency_ms=self.elapsed(s))
