"""Build every numerical statement from a reproducible result cell."""

from dataclasses import dataclass
from decimal import Decimal

from analyst.analysis.calculations import Insufficient, Table, calculate, summarize_values
from analyst.analysis.intent import Intent
from analyst.analysis.verification import sources
from analyst.database.connection import Result


@dataclass(frozen=True)
class Claim:
    label: str
    value: Decimal | int
    unit: str
    result_row: int
    evidence_rows: tuple[int, ...]

    @property
    def display(self):
        if self.unit == "BRL":
            return f"BRL {self.value:,.2f}"
        if self.unit == "%":
            return f"{self.value:,.2f}%"
        if self.unit == "days":
            return f"{self.value:,.2f} days"
        if self.unit == "count":
            return f"{self.value:,}"
        return f"{self.value:.2f}"


@dataclass(frozen=True)
class Answer:
    answer: str
    findings: tuple[str, ...]
    claims: tuple[Claim, ...]
    source_tables: tuple[str, ...]
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]


def compose(intent: Intent, table: Table, evidence: Result) -> Answer:
    assumptions = []
    limitations = []
    if intent.status:
        assumptions.append(f"Order status is {intent.status}.")
    if intent.state:
        assumptions.append(f"Customer state is {intent.state}.")
    if intent.metric in ("gmv", "aov", "growth"):
        assumptions.append("Item prices exclude freight and use the purchase date.")
    if intent.metric == "retention":
        assumptions.append(
            f"First delivered purchase in {intent.cohort[0]}, another in {intent.cohort[1]}."
        )
    if intent.min_orders:
        assumptions.append(f"At least {intent.min_orders} distinct eligible orders per group.")
    if intent.metric == "growth" and intent.group not in {"month", "year"}:
        assumptions.append("Each group has positive revenue in both periods.")
    if intent.metric in ("customers", "repeat", "retention"):
        assumptions.append("A person is represented by customer_unique_id.")
    if intent.metric == "reviews":
        assumptions.append(
            "Reviewed orders have equal weight."
            if intent.order_weighted
            else "Each review record has equal weight."
        )
    if intent.metric in ("duration", "late", "on_time") or intent.group == "delivery":
        assumptions.append("Only deliveries with the required dates are included.")
    if intent.metric in ("late", "on_time") or intent.group == "delivery":
        assumptions.append(
            "Late means after the promised calendar date. On time includes the promised date."
        )
    if intent.metric == "sellers":
        assumptions.append(f"Each eligible seller has at least {intent.threshold} distinct orders.")
    if intent.metric == "difference":
        assumptions.append(
            f"Items with freight and payments are totaled separately. Orders must have both and differ by more than BRL {intent.threshold}."
        )
    if intent.group == "category":
        assumptions.append("Unnamed product categories are excluded.")
    if intent.years or intent.months:
        period = ", ".join(str(y) for y in intent.years)
        months = ", ".join(str(m) for m in intent.months)
        assumptions.append(
            f"Purchase years {period}" + (f", calendar months {months}." if months else ".")
        )
    if not intent.years or any(y != 2017 for y in intent.years):
        limitations.append(
            "The snapshot has sparse boundary months and partial first and last years."
        )
    if intent.limit:
        limitations.append("Only the requested ranked subset is shown.")
    claims = tuple(
        Claim(
            str(row[0]) if len(row) > 1 else intent.label,
            row[-1],
            intent.unit,
            idx,
            table.sources[idx],
        )
        for idx, row in enumerate(table.rows)
    )
    findings = []
    if not claims:
        answer = "No qualifying observations were found. A numerical estimate is unavailable."
    elif not intent.group or intent.group == "year":
        if intent.unit == "count":
            noun = {
                "orders": "orders",
                "items": "order items",
                "products": "distinct products",
                "customers": "unique customers",
                "sellers": "sellers meeting the order threshold",
                "difference": "orders with a payment discrepancy",
            }[intent.metric]
            answer = f"The data show {claims[0].display} {noun}."
        else:
            answer = f"{intent.label} was {claims[0].display}."
    else:
        ranked = summarize_values([c.value for c in claims], "rank")
        peak = claims[ranked.index(1)]
        if intent.group == "month":
            verb = "were" if intent.unit == "count" else "was"
            answer = f"{intent.label} in {claims[-1].label} {verb} {claims[-1].display}."
        elif intent.group == "delivery":
            answer = (
                "Average review scores by delivery outcome were "
                + ", ".join(f"{c.display} for {c.label.replace('_', ' ')}" for c in claims)
                + "."
            )
        else:
            lead = claims[0]
            position = "lowest" if intent.ascending else "highest"
            measure = "order count" if intent.metric == "orders" else intent.label.lower()
            answer = (
                f"{lead.label} had the {position} {measure} in this selection ({lead.display})."
            )
        if len(claims) > 1 and intent.group != "delivery":
            low = claims[ranked.index(max(ranked))]
            findings = [
                f"Highest observed value in this selection was {peak.display} ({peak.label}).",
                f"Lowest observed value in this selection was {low.display} ({low.label}).",
            ]
    return Answer(
        answer,
        tuple(findings),
        claims,
        sources(evidence.executed_sql),
        tuple(assumptions),
        tuple(limitations),
    )


def verify_output(intent: Intent, evidence: Result, table: Table, answer: Answer):
    """Regenerate all allowed prose and claims. A model cannot supply extra numerical text."""
    recalculated = calculate(intent, evidence)
    if recalculated != table or compose(intent, recalculated, evidence) != answer:
        raise Insufficient("The answer or an evidence link failed deterministic verification.")
