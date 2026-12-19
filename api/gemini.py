"""Bounded Gemini graph. SQL first, independent local contracts when applicable."""

import os
import re

from langgraph.graph import END, START, StateGraph

from analyst.agent.graph import Attempt
from analyst.agent.prompts import system_prompt, user_prompt
from analyst.agent.verified import ReviewState
from analyst.analysis.calculations import Insufficient
from analyst.analysis.intent import Unclear
from analyst.llm.client import Client, ModelError, Usage
from decision.review import issues, materialize
from decision.scope import local_contract, scope
from insights.agent import Analyst, verify

MODEL = "gemini-3.8-flash"


def configuration():
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        return "missing_key"
    try:
        cloud = Client(free_provider="gemini")
    except ValueError:
        return "invalid_config"
    if cloud.model != MODEL or cloud.call_limit < 1:
        return "invalid_config"
    return "configured"


def failure_reason(error):
    # Provider response bodies may contain sensitive details. Use fixed messages.
    if "(429)" in str(error):
        return "Gemini quota or rate limit reached. Try again later."
    if any(code in str(error) for code in ("(400)", "(401)", "(403)")):
        return "Google rejected the request. Check the key, project access and API settings."
    if "(404)" in str(error):
        return "Gemini 3.8 Flash is unavailable for this project."
    if "structured response" in str(error):
        return "Gemini did not return a usable SQL proposal."
    return "Gemini could not complete the request."


class GeminiAnalyst(Analyst):
    """Gemini gets the analytical question independently of the local parser."""

    def __init__(self, db, local_client, *, cloud=None, corrections=1):
        super().__init__(db, local_client, audit=True)
        self.cloud = cloud if cloud is not None else Client(free_provider="gemini")
        if self.cloud.provider != "gemini" or self.cloud.model != MODEL or self.cloud.cap != 0:
            raise ValueError("Only the free Gemini preset is supported.")
        self.cloud.timeout = min(self.cloud.timeout, 180)
        self.corrections = min(corrections, 1, self.limits.corrections, self.cloud.max_calls - 1)

    def build_graph(self):
        graph = StateGraph(ReviewState)
        for name in (
            "plan",
            "resolve",
            "inspect",
            "generate",
            "validate_sql",
            "execute",
            "review",
            "charting",
            "finish",
        ):
            graph.add_node(name, getattr(self, name), input_schema=ReviewState)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges(
            "plan", lambda s: "resolve" if s["status"] == "planned" else "finish"
        )
        graph.add_conditional_edges(
            "resolve", lambda s: "inspect" if s["status"] == "planned" else "finish"
        )
        graph.add_conditional_edges(
            "inspect", lambda s: "generate" if s["status"] == "ready" else "finish"
        )
        graph.add_conditional_edges(
            "generate", lambda s: "validate_sql" if s["generation"] else "review"
        )
        graph.add_conditional_edges(
            "validate_sql", lambda s: "execute" if s["status"] == "validated" else "review"
        )
        graph.add_edge("execute", "review")
        graph.add_conditional_edges(
            "review",
            lambda s: (
                "generate"
                if s["status"] == "repair"
                else ("charting" if s.get("answer") else "finish")
            ),
        )
        graph.add_edge("charting", "finish")
        graph.add_edge("finish", END)
        return graph.compile()

    def resolve(self, s):
        question = s["question"]
        if re.search(
            r"\b(euros?|usd|dollars?|refunds?|profits?|returns|returned|refunded|discounts?)\b",
            question,
            re.I,
        ):
            return dict(
                status="unsupported", message="The requested measure or currency is unavailable."
            )
        try:
            request = scope(question)
        except Unclear as e:
            return dict(status="clarify", message=str(e))
        intent = local_contract(question, request)
        return dict(
            intent=intent,
            trace=[*s["trace"], "check_scope", "local_contract" if intent else "sql_review_only"],
        )

    def generate(self, s):
        previous = s["attempts"]
        usage = Usage()
        prompt = system_prompt(s["plan"], s["schema"]) + (
            "\nReturn one numeric measure, optionally preceded by the requested group. "
            "Use meaningful aliases equal to expected_columns. Prefer half-open purchase date "
            "intervals. Join on explicit qualified keys. Do not return comments or personal text."
        )
        question = s["question"]
        retry = previous and previous[-1].status == "model_error"
        if previous and not retry:
            # Only allowlisted diagnostics, the user's question, and the provider's
            # own already validated SQL. Never forward results or server messages.
            question = user_prompt(question, previous[-1].sql, ", ".join(s["checks"]))
        try:
            draft = self.cloud.generate(prompt, question, usage, remaining=1)
            attempt = Attempt(sql=draft.sql, usage=usage)
        except ModelError as exc:
            draft = None
            attempt = Attempt(
                status="model_error",
                error=failure_reason(exc),
                usage=usage,
                recoverable=any(f"({code})" in str(exc) for code in (502, 503, 504, "connection")),
            )
        return dict(
            generation=draft,
            result=None,
            attempts=[*previous, attempt],
            status=attempt.status,
            trace=[
                *s["trace"],
                "retry_transport" if retry else "correct_sql" if previous else "gemini_sql",
            ],
        )

    def review(self, s):
        trace = [*s["trace"], "review_sql"]
        used = sum(a.attempted for a in s["attempts"])
        local = s.get("evidence")
        if local:
            used += 1
        request = scope(s["question"])
        candidate = s["result"]
        if (
            s["status"] == "model_error"
            and s["attempts"][-1].recoverable
            and len(s["attempts"]) <= self.corrections
            and self.cloud.calls < self.cloud.call_limit
        ):
            return dict(status="repair", checks=["temporary_failure"], trace=trace)
        errors = []
        if candidate:
            errors = issues(request, candidate, s["generation"])
        elif s["status"] == "query_error" and s["attempts"][-1].recoverable:
            errors = ["query_error", s["attempts"][-1].error]
        else:
            errors = ["no_executable_draft"]
        fallback = (
            not candidate
            and all(a.status == "model_error" for a in s["attempts"][:-1])
            and s["status"] in {"rejected", "model_error"}
        )
        output = {}
        if s.get("intent") and (not errors or fallback):
            if not local and used < self.limits.queries:
                step = super().components(s)
                local = step.get("evidence")
                used = step["queries"]
                trace.append("query_components")
            if local:
                try:
                    state = {**s, "evidence": local}
                    calculated = super().verify(state)
                    if "table" not in calculated:
                        raise Insufficient("No complete calculation.")
                    state.update(calculated)
                    state.update(super().analyze(state))
                    if state["status"] != "verified":
                        raise Insufficient("Incomplete calculation.")
                    verify(state)
                    errors = state.get("checks", [])
                    if not errors or fallback:
                        output = dict(
                            status="verified",
                            answer=state["answer"],
                            message=state["message"],
                            table=state["table"],
                            evidence=local,
                        )
                        trace.extend(
                            [
                                "local_fallback" if fallback else "independent_match",
                                "validate_claims",
                            ]
                        )
                except (Insufficient, ArithmeticError):
                    errors = ["incomplete_evidence"]
            else:
                errors = ["evidence_unavailable"]
        elif not errors and candidate:
            try:
                intent, table, answer = materialize(request, candidate)
                output = dict(
                    status="checked",
                    intent=intent,
                    table=table,
                    answer=answer,
                    evidence=candidate,
                    message=answer.answer,
                )
                trace.extend(["scope_checked", "link_result_cells"])
            except (Insufficient, ArithmeticError):
                errors = ["unsupported_result_shape"]
        if not output:
            repair = (
                len(s["attempts"]) <= self.corrections
                and used + int(bool(s.get("intent") and not local)) < self.limits.queries
                and self.cloud.calls < self.cloud.call_limit
                and (candidate or s["attempts"][-1].recoverable and s["status"] == "query_error")
                and not {
                    "incomplete_evidence",
                    "evidence_unavailable",
                    "free_text_excluded",
                }.intersection(errors)
            )
            if repair:
                output = dict(status="repair", evidence=local)
                trace.append("needs_correction")
            else:
                output = dict(
                    status="unverified",
                    message="I could not confirm the requested calculation. Please clarify the measure, filters or grouping.",
                )
                trace.append("withhold")
        return dict(**output, queries=used, checks=errors, trace=trace)

    def finish(self, s):
        return dict(
            trace=[*s["trace"], "finish"], queries=s.get("queries", 0), latency_ms=self.elapsed(s)
        )
