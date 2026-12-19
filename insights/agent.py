"""Local graph extension. Phase 4 remains independently reproducible."""

import re
from dataclasses import replace

from sqlalchemy.exc import SQLAlchemyError

from analyst.agent.planning import plan_question
from analyst.agent.verified import VerifiedAnalyst
from analyst.analysis.answers import verify_output
from analyst.analysis.calculations import Insufficient
from analyst.analysis.intent import MONTHS, Unclear, interpret
from analyst.analysis.verification import compare_candidate, sources
from analyst.database.connection import QueryFailure
from insights.measures import Extra, compute, extra, sql_for


def parse(question):
    text = " ".join(question.casefold().replace("cancelled", "canceled").split())
    text = re.sub(r"\bmerchants?\b", lambda m: "sellers" if m[0].endswith("s") else "seller", text)
    text = re.sub(r"\b(?:highest|largest|biggest) to (?:lowest|smallest)\b", "descending", text)
    text = re.sub(r"\b(?:lowest|smallest) to (?:highest|largest|biggest)\b", "lowest first", text)
    if re.search(
        r"\b(?:refunds?|returns|refunded|returned|non[- ]delivered|not delivered|except|excepting|excluding canceled|in euros|usd)\b",
        text,
    ):
        return None
    extended = extra(text)
    if extended:
        return extended
    # Treat formatting directions as such, not as additional filters or measures.
    text = re.sub(
        r"\bin (?:chronological|time|date|that|this|calendar|descending|ascending|alphabetical) order\b",
        "",
        text,
    )
    text = re.sub(r"\b(?:each person once|each buyer once)\b", "unique people", text)
    text = re.sub(
        r"\b(?:count|number of|how many) (?:distinct |unique )?(?:buyers|customers|people) (in|from) ([a-z]{2})\b",
        r"how many unique people \1 \2",
        text,
    )
    text = re.sub(
        r"\b(?:how much (?:did (?:customers|buyers) pay|was paid)|total paid|sum of payments)\b",
        "total payment value",
        text,
    )
    text = re.sub(r"\b(?:amounts? paid|payment totals?)\b", "payment value", text)
    text = re.sub(
        r"\b(?:category|name|label|state|code|month|yyyy-mm) and (?:freight|sales|revenue|orders|payments)\b",
        "output columns",
        text,
    )
    text = re.sub(r"\b(?:mom|month on month)\b", "month-over-month", text)
    base = re.search(
        r"\b(?:use|take|using|with) ([a-z]+) as (?:the )?(?:(?:first|initial|starting|prior) )?base(?:line)?\b",
        text,
    )
    if base and base[1] in MONTHS:
        text = text[: base.start()] + text[base.end() :]
    intent = interpret(text, plan_question(text))
    if not intent:
        return None
    if intent.metric == "growth" and intent.group == "month" and base:
        if MONTHS.get(base[1]) != ((min(intent.months) - 2) % 12 + 1):
            raise Unclear("Use the preceding calendar month as the growth base.")
    if intent.group and intent.group not in ("month", "year", "delivery"):
        if re.search(r"\b(?:ascending|increasing)\b", text) and not re.search(
            r"highest|largest|descending|top|ties|most", text
        ):
            intent = replace(intent, ascending=True)
        if re.search(r"\bdescending\b", text) and not re.search("ties|bottom|lowest|fewest", text):
            intent = replace(intent, ascending=False)
    return intent


def verify(state):
    i, e = state["intent"], state["evidence"]
    if isinstance(i, Extra):
        if compute(i, e) != (state["table"], state["answer"]):
            raise Insufficient("A measured claim failed verification.")
    else:
        verify_output(i, e, state["table"], state["answer"])


class Analyst(VerifiedAnalyst):
    def resolve(self, s):
        try:
            intent = parse(s["question"])
            if intent and intent.months and not intent.years:
                raise Unclear("Please specify a purchase year.")
        except Unclear as exc:
            return dict(status="clarify", intent=None, message=str(exc))
        if intent is None and self.verified_only:
            return dict(
                status="unverified",
                intent=None,
                message="I could not verify all the requested details. Try one measure with a purchase period or grouping.",
                trace=[*s["trace"], "no_metric_contract"],
            )
        return dict(intent=intent, trace=[*s["trace"], "resolve_metric"])

    def components(self, s):
        if not isinstance(s["intent"], Extra):
            return super().components(s)
        used = sum(a.attempted for a in s["attempts"])
        if used >= self.limits.queries:
            return dict(status="insufficient", message="Query budget reached.", queries=used)
        try:
            sql = sql_for(s["intent"])
            self.db.schema(sources(sql))
            result = self.db.execute(sql)
        except (ValueError, RuntimeError, SQLAlchemyError, QueryFailure):
            return dict(
                status="insufficient",
                message="Evidence query unavailable.",
                queries=used + 1,
                trace=[*s["trace"], "evidence_failed"],
            )
        return dict(evidence=result, queries=used + 1, trace=[*s["trace"], "query_components"])

    def verify(self, s):
        if not isinstance(s["intent"], Extra):
            return super().verify(s)
        try:
            table, answer = compute(s["intent"], s["evidence"])
        except Insufficient as exc:
            return dict(status="insufficient", message=str(exc))
        checks = (
            compare_candidate(s["intent"], s["result"], table, s["generation"].expected_columns)
            if s["result"]
            else (["no_executable_draft"] if s["attempts"] else [])
        )
        return dict(
            table=table,
            answer=answer,
            checks=checks,
            trace=[*s["trace"], "verify_grain_and_values"],
        )

    def analyze(self, s):
        if not isinstance(s["intent"], Extra):
            return super().analyze(s)
        verify(s)
        return dict(
            status="verified" if s["answer"].claims else "empty",
            message=s["answer"].answer,
            trace=[*s["trace"], "compute", "validate_claims"],
        )
