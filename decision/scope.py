"""Scope safeguards shared by SQL review and the optional local calculator."""

import re
from dataclasses import dataclass, replace

from analyst.analysis.intent import MONTHS, NUMBERS, STATES, STATUSES, Unclear, period
from insights.agent import parse

STATE = re.compile(
    r"\b(?:in|from|for|to|within|of|state|and|or|based in)\s+(?:the state of )?([a-z]{2})\b", re.I
)
RANK = re.compile(
    r"\b(?:top|bottom|which|rank|list|give|show|leading|highest|lowest|first)\s+(?:the )?(\d+|"
    + "|".join(NUMBERS)
    + r")\b(?![- ](?:stars?|months?|years?|orders?|days?|times?|purchases?)\b)"
)
MONTH = r"\b(?:" + "|".join(MONTHS) + r")\b"


@dataclass(frozen=True)
class Scope:
    text: str
    states: tuple[str, ...]
    state_field: str
    limit: int
    years: tuple[int, ...]
    months: tuple[int, ...]
    statuses: tuple[str, ...]
    seller_city: bool
    people: bool
    monthly: bool


def scope(question):
    text = " ".join(question.casefold().replace("cancelled", "canceled").split())
    states = {
        raw.upper()
        for raw in STATE.findall(question)
        if raw.upper() in STATES and (raw.isupper() or raw.lower() not in {"to", "go", "am", "me"})
    }
    # Also accept a state code in attributive position, e.g. 'SP customers'.
    states.update(set(re.findall(r"\b[A-Z]{2}\b", question)) & STATES)
    seller = bool(
        re.search(r"\b(?:seller|merchant)s?\b", text)
        and not re.search(r"customer|buyer|people", text)
    )
    rank = RANK.search(text)
    limit = 0
    if (
        rank
        and not re.fullmatch(r"(?:19|20)\d{2}", rank[1])
        and re.search(
            r"rank|leading|highest|lowest|largest|smallest|fewest|most|top|bottom|which|list|show",
            text,
        )
    ):
        limit = int(rank[1]) if rank[1].isdigit() else NUMBERS[rank[1]]
        if not 1 <= limit <= 100:
            raise Unclear("Specify a ranking size between one and 100.")
    # A preceding base month is used for the first change, outside the displayed range.
    window = (
        re.split(r"\b(?:starting from|using|with)\s+(?:the )?" + MONTH, text)[0]
        if re.search("growth|change", text)
        else text
    )
    years = tuple(dict.fromkeys(map(int, re.findall(r"\b(?:19|20)\d{2}\b", text))))
    try:
        _, months = period(window)
    except Unclear:
        months = ()
    if not years and (re.search(MONTH, text) or re.search(r"\bq[1-4]\b|quarter\b", text)):
        raise Unclear("Please specify a calendar year.")
    if re.search(
        r"\b(last|this|next|past|previous) (month|quarter|year|week)|\b(yesterday|today)\b", text
    ):
        raise Unclear("Which calendar period should I use?")
    if any(y < 2016 or y > 2018 for y in years):
        raise Unclear("Purchases run from September 2016 through October 2018.")
    if (
        any((y == 2016 and m < 9) or (y == 2018 and m > 10) for y in years for m in months)
        and len(years) == 1
    ):
        raise Unclear("The requested month is outside the purchase snapshot.")
    statuses = tuple(status for status in STATUSES if re.search(r"\b" + status + r"\b", text))
    return Scope(
        text,
        tuple(sorted(states)),
        "seller_state" if seller else "customer_state",
        limit,
        years,
        months,
        statuses,
        seller and bool(re.search(r"\bcit(?:y|ies)\b", text)),
        bool(
            re.search(
                r"\b(?:unique|different|distinct)\s+(?:people|customers?|buyers?)|each (?:person|customer|buyer) (?:only )?once|how many (?:people|customers|buyers)",
                text,
            )
        ),
        bool(
            re.search(
                r"monthly|per month|by (?:purchase )?month|each month|month.over.month|yyyy-mm",
                text,
            )
        ),
    )


def local_contract(question, request):
    """A local answer may only use a metric that preserves the requested scope."""
    t = request.text
    try:
        intent = parse(question)
    except Unclear:
        return None
    if not intent or request.seller_city or len(request.states) > 1:
        return None
    if re.search(
        r"\b(?:except|excluding|without|non[- ]delivered|not delivered|refunds?|discounts?|median|since|before|after|until|daily|weekly|hourly|within \d+|relative to the|only those)\b",
        t,
    ):
        return None
    if request.people and intent.metric not in {"customers", "repeat", "retention"}:
        return None
    if request.monthly and intent.group != "month":
        return None
    if (
        re.search(
            r"\b(?:maximum|minimum|largest|smallest|highest|lowest|cheapest|most expensive)\b", t
        )
        and not intent.group
        and not getattr(intent, "operation", "")
    ):
        return None
    if re.search(r"\b(?:cities|city|towns?)\b", t) and intent.group != "city":
        return None
    if re.search(r"\b(?:average|mean|avg)\b", t) and intent.metric in {
        "payments",
        "orders",
        "freight",
        "items",
        "gmv",
        "products",
        "directory",
    }:
        return None
    if intent.metric == "directory" and re.search(
        r"\b(?:products?|orders?|items?|purchases?|review|sales)\b", t
    ):
        return None
    if (
        request.statuses
        and intent.metric not in {"cancellation", "missing"}
        and set(request.statuses) != {intent.status}
    ):
        return None
    if request.states:
        if (intent.metric == "directory") != (request.state_field == "seller_state"):
            return None
        intent = replace(intent, state=request.states[0])
    elif intent.state:
        return None
    if request.limit:
        if not intent.group or intent.group in {"month", "year"}:
            return None
        intent = replace(intent, limit=request.limit)
    if not intent.cohort:
        if set(intent.years) != set(request.years):
            return None
        if intent.months and not intent.years:
            return None
        if request.months and intent.months != request.months:
            if (
                intent.metric == "growth"
                and intent.group == "month"
                and set(intent.months) & set(request.months)
            ):
                intent = replace(intent, months=request.months)
            else:
                return None
    return intent
