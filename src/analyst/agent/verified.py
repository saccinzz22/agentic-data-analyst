"""Phase 3 graph. A business metric is checked against its own database components."""

from langgraph.graph import END, START, StateGraph
from sqlalchemy.exc import SQLAlchemyError

from analyst.agent.graph import Analyst, Limits, State
from analyst.analysis.answers import Answer, compose, verify_output
from analyst.analysis.calculations import Insufficient, Table, calculate
from analyst.analysis.charts import ChartSpec, choose_chart, render
from analyst.analysis.facts import evidence_sql
from analyst.analysis.intent import Intent, Unclear, interpret
from analyst.analysis.verification import compare_candidate, sources
from analyst.database.connection import QueryFailure, Reader, Result
from analyst.guardrails.sql_validator import RejectedSQL
from analyst.llm.client import Client


class ReviewState(State, total=False):
    intent: Intent | None
    evidence: Result
    table: Table
    answer: Answer
    chart: ChartSpec | None
    checks: list[str]
    queries: int


class VerifiedAnalyst(Analyst):
    """Reuse Phase 2's nodes and SQL boundary, with an extra independent evidence branch."""

    def __init__(
        self,
        db: Reader,
        client: Client,
        *,
        audit=False,
        limits: Limits | None = None,
        verified_only=False,
    ):
        if not client.local:
            raise ValueError("Phase 3 is local only")
        if audit and verified_only:
            raise ValueError("Select audit or verified-only mode")
        self.verified_only = verified_only
        self.audit = audit
        super().__init__(db, client, limits)

    def build_graph(self):
        graph = StateGraph(ReviewState)
        for name in (
            "plan",
            "resolve",
            "inspect",
            "generate",
            "validate_sql",
            "execute",
            "components",
            "verify",
            "analyze",
            "charting",
            "finish",
        ):
            # The inherited Phase 2 nodes otherwise expose only State to their routers.
            graph.add_node(name, getattr(self, name), input_schema=ReviewState)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges(
            "plan", lambda s: "resolve" if s["status"] == "planned" else "finish"
        )
        graph.add_conditional_edges(
            "resolve", lambda s: "inspect" if s["status"] == "planned" else "finish"
        )
        graph.add_conditional_edges("inspect", self.select_path)
        graph.add_conditional_edges(
            "generate",
            lambda s: (
                "validate_sql" if s["generation"] else ("components" if s["intent"] else "finish")
            ),
        )
        graph.add_conditional_edges("validate_sql", self.next_step)
        graph.add_conditional_edges("execute", self.next_step)
        graph.add_conditional_edges(
            "components", lambda s: "verify" if s.get("evidence") else "finish"
        )
        graph.add_conditional_edges("verify", lambda s: "analyze" if s.get("table") else "finish")
        graph.add_conditional_edges(
            "analyze", lambda s: "charting" if s.get("answer") else "finish"
        )
        graph.add_edge("charting", "finish")
        graph.add_edge("finish", END)
        return graph.compile()

    def resolve(self, s: ReviewState):
        try:
            intent = interpret(s["question"], s["plan"])
            if intent is None and self.verified_only:
                return dict(
                    status="unverified",
                    intent=None,
                    trace=[*s["trace"], "no_metric_contract"],
                    message="The requested calculation is outside verified coverage. No result was issued.",
                )
            if intent and intent.months and not intent.years:
                raise Unclear("Which calendar year should I use?")
        except Unclear as exc:
            return dict(status="clarify", message=str(exc), intent=None)
        return dict(intent=intent, trace=[*s["trace"], "resolve_metric"])

    def select_path(self, s: ReviewState):
        if s["status"] != "ready":
            return "finish"
        if not s["intent"]:
            return "generate"
        # Reserve one execution for checked evidence. Never spend it on a draft.
        return "generate" if self.audit and self.limits.queries >= 2 else "components"

    def next_step(self, s: ReviewState):
        if s["status"] == "validated":
            return "execute"
        if s["intent"]:
            return "components"
        return super().route(s)

    def components(self, s: ReviewState):
        used = sum(a.attempted for a in s["attempts"])
        if used >= self.limits.queries:
            return dict(status="insufficient", message="The evidence query budget is exhausted.")
        try:
            sql = evidence_sql(s["intent"])
            # A derived metric can require another table beyond the draft's selected schema.
            extra = set(sources(sql)) - set(s["plan"].tables)
            if extra:
                self.db.schema(tuple(sorted(extra)))
            evidence = self.db.execute(sql)
        except (QueryFailure, RejectedSQL, SQLAlchemyError, RuntimeError, ValueError):
            return dict(
                status="insufficient",
                message="The evidence query could not be verified.",
                queries=used + 1,
                trace=[*s["trace"], "evidence_failed"],
            )
        return dict(evidence=evidence, queries=used + 1, trace=[*s["trace"], "query_components"])

    def verify(self, s: ReviewState):
        try:
            table = calculate(s["intent"], s["evidence"])
        except Insufficient as exc:
            return dict(
                status="insufficient", message=str(exc), trace=[*s["trace"], "evidence_incomplete"]
            )
        issues = []
        if s["result"] is not None:
            issues = compare_candidate(
                s["intent"], s["result"], table, s["generation"].expected_columns
            )
        elif s["attempts"]:
            issues = ["no_executable_draft"]
        return dict(table=table, checks=issues, trace=[*s["trace"], "verify_grain_and_values"])

    def analyze(self, s: ReviewState):
        try:
            answer = compose(s["intent"], s["table"], s["evidence"])
            verify_output(s["intent"], s["evidence"], s["table"], answer)
        except Insufficient as exc:
            return dict(status="insufficient", message=str(exc))
        return dict(
            status="verified" if answer.claims else "empty",
            answer=answer,
            message=answer.answer,
            trace=[*s["trace"], "compute", "validate_claims"],
        )

    def charting(self, s: ReviewState):
        spec = choose_chart(s["intent"], s["table"])
        if spec:
            try:
                render(spec, s["table"])
            except ValueError:
                spec = choose_chart(s["intent"], s["table"], "table")
        return dict(chart=spec, trace=[*s["trace"], "chart" if spec else "skip_chart"])

    def finish(self, s: ReviewState):
        extra = dict(
            queries=s.get("queries", sum(a.attempted for a in s["attempts"])),
            trace=[*s["trace"], "finish"],
            latency_ms=self.elapsed(s),
        )
        if s["status"] in {"executed", "truncated"} and not s.get("intent"):
            return dict(
                **extra,
                status="unverified",
                message="No supported metric contract covers all requested details. No numerical answer was released.",
            )
        if s["status"] in {
            "verified",
            "unverified",
            "empty",
            "insufficient",
            "clarify",
            "unsupported",
            "refused",
            "unavailable",
        }:
            return extra
        return {**super().finish(s), **extra}
