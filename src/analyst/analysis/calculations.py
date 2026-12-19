"""Bounded calculations. Amounts and ratios retain Decimal precision until presentation."""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

import numpy as np
import pandas as pd

from analyst.analysis.facts import previous_month, requested_months, required_months
from analyst.analysis.intent import Intent
from analyst.database.connection import Result


class Insufficient(ValueError):
    """The data cannot support the requested conclusion."""


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    # Each derived row cites zero-based input row indices in the evidence query.
    sources: tuple[tuple[int, ...], ...]
    formula: str


def numeric(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise Insufficient("Expected a numeric measure.")
    number = Decimal(str(value))
    if not number.is_finite():
        raise Insufficient("A measure was not finite.")
    return number


def rounded(value: Decimal):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def change(current, base):
    a, b = numeric(current), numeric(base)
    return rounded(100 * (a - b) / b) if b else None


def summarize_values(
    values,
    operation: Literal["sum", "mean", "median", "rank", "describe", "histogram", "correlation"],
    other=None,
):
    """Statistical tool for already aggregated numerical series, never arbitrary expressions."""
    series = pd.Series([float(numeric(x)) for x in values], dtype=float)
    if series.empty or not np.isfinite(series).all():
        raise Insufficient("A nonempty finite series is required.")
    if operation == "rank":
        return series.rank(method="dense", ascending=False).astype(int).tolist()
    if operation == "describe":
        return series.describe().dropna().to_dict()
    if operation == "histogram":
        counts, edges = np.histogram(series, bins=min(10, len(series)))
        return {"counts": counts.tolist(), "edges": edges.tolist()}
    if operation == "correlation":
        if other is None or len(other) != len(series) or len(series) < 2:
            raise Insufficient("Use at least two pairs of numeric observations.")
        second = np.array([float(numeric(x)) for x in other])
        if not np.isfinite(second).all() or np.ptp(second) == 0 or series.nunique() == 1:
            raise Insufficient("Correlation requires varying finite values.")
        return float(np.corrcoef(series.to_numpy(), second)[0, 1])
    if operation not in ("sum", "mean", "median"):
        raise ValueError("Unknown analytical operation")
    return float({"sum": series.sum, "mean": series.mean, "median": series.median}[operation]())


def check_facts(intent: Intent, result: Result):
    fields = (
        ("amount", "observations") if not intent.group else ("bucket", "amount", "observations")
    )
    if result.truncated or result.columns != fields:
        raise Insufficient(
            "The evidence is incomplete or its columns differ from the metric contract."
        )
    if not intent.group and len(result.rows) != 1:
        raise Insufficient("A scalar metric needs a single aggregate row.")
    if intent.limit and len(result.rows) > intent.limit:
        raise Insufficient("Too many groups for this ranking.")
    buckets = set()
    previous = None
    for row in result.rows:
        if len(row) != len(fields):
            raise Insufficient("Unexpected evidence width.")
        if intent.group:
            if not isinstance(row[0], str) or not row[0] or row[0] in buckets:
                raise Insufficient("A group is missing or duplicated.")
            buckets.add(row[0])
        amount, count = row[-2:]
        if type(count) is not int or count < 0 or (amount is None and count):
            raise Insufficient("Invalid sample count or missing amount.")
        if not count and amount not in (0, None) or amount is None and intent.unit == "count":
            raise Insufficient("Evidence amount is inconsistent with the observation count.")
        if amount is not None and numeric(amount) < 0:
            raise Insufficient("An evidence component was negative.")
        if intent.group and not count:
            raise Insufficient("Each group needs qualifying observations.")
        if intent.group in {
            "customer_state",
            "seller_state",
            "category",
            "seller",
            "payment_type",
            "status",
        }:
            score = numeric(amount)
            if intent.unit == "%" or intent.metric in ("aov", "reviews", "duration"):
                score /= count
            key = (score if intent.ascending else -score, row[0])
            if previous is not None and key < previous:
                raise Insufficient("The ranking or its tie break is out of order.")
            previous = key
    if intent.group in ("month", "year"):
        if any(not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", p) for p in buckets):
            raise Insufficient("Expected calendar month labels.")
        if [r[0] for r in result.rows] != sorted(buckets):
            raise Insufficient("Monthly evidence must be in chronological order.")
        requested = required_months(intent)
        if requested and buckets and set(requested) != buckets:
            raise Insufficient("The selected window has missing or unexpected months.")
        if not requested and intent.years == (2017,) and buckets and len(buckets) != 12:
            raise Insufficient("The complete purchase year has missing months.")
        if intent.metric == "growth" and not buckets:
            raise Insufficient("The requested growth periods have no comparable evidence.")
        if any(intent.years and int(p[:4]) not in intent.years for p in buckets - set(requested)):
            raise Insufficient("A returned month is outside the requested years.")
    if intent.group == "delivery" and buckets and buckets != {"late", "on_time"}:
        raise Insufficient("Both delivery groups are needed for a comparison.")


def growth(intent: Intent, rows: list[tuple]) -> Table:
    by_month = {bucket: (idx, numeric(amount)) for idx, (bucket, amount, _) in enumerate(rows)}
    if intent.group == "year":
        totals = []
        for y in intent.years:
            amounts = [v for k, (_, v) in by_month.items() if k.startswith(f"{y}-")]
            totals.append(sum(amounts))
        value = change(totals[1], totals[0])
        if value is None:
            raise Insufficient("Growth is undefined for a zero base.")
        return Table(
            ("growth_pct",),
            ((value,),),
            (tuple(range(len(rows))),),
            "100 × (later period sum − earlier period sum) / earlier period sum",
        )
    output = []
    refs = []
    for period in requested_months(intent):
        before, base = by_month[previous_month(period)]
        now, current = by_month[period]
        delta = change(current, base)
        if delta is None:
            raise Insufficient("Growth is undefined for a zero base.")
        output.append((period, delta))
        refs.append((before, now))
    return Table(
        ("month", "growth_pct"),
        tuple(output),
        tuple(refs),
        "100 × (current amount − previous calendar month amount) / previous amount",
    )


def group_growth(intent: Intent, result: Result) -> Table:
    if result.truncated or result.columns != ("bucket", "base_amount", "comparison_amount"):
        raise Insufficient("Expected complete period totals for each group.")
    scores = []
    labels = set()
    for idx, row in enumerate(result.rows):
        if len(row) != 3 or not isinstance(row[0], str) or not row[0] or row[0] in labels:
            raise Insufficient("Missing or duplicate group label.")
        labels.add(row[0])
        base, later = map(numeric, row[1:])
        if min(base, later) <= 0:
            raise Insufficient("Both periods require positive revenue.")
        scores.append((row[0], 100 * (later - base) / base, idx))
    scores.sort(key=lambda x: (x[1] if intent.ascending else -x[1], x[0]))
    selected = scores[: intent.limit or None]
    return Table(
        (intent.group, "growth_pct"),
        tuple((k, rounded(v)) for k, v, _ in selected),
        tuple((idx,) for _, _, idx in selected),
        "100 × (comparison_amount − base_amount) / base_amount",
    )


def calculate(intent: Intent, result: Result) -> Table:
    if intent.metric == "growth" and intent.group not in {"month", "year"}:
        return group_growth(intent, result)
    check_facts(intent, result)
    if intent.metric == "growth":
        return growth(intent, result.rows)
    name = intent.metric + ("_pct" if intent.unit == "%" else "")
    cols = (intent.group, name) if intent.group else (name,)
    formula = "amount"
    rows = []
    refs = []
    for idx, row in enumerate(result.rows):
        amount, n = row[-2:]
        if not n and intent.unit != "count":
            continue
        value = numeric(amount)
        if intent.unit == "count":
            if value != value.to_integral_value() or value > n:
                raise Insufficient("Count exceeds the eligible population.")
            value = int(value)
        elif intent.unit == "%":
            if value != value.to_integral_value() or value > n:
                raise Insufficient("A rate requires an integer numerator within the population.")
            value = rounded(100 * value / n)
            formula = "100 × amount / observations"
        elif intent.metric in ("reviews", "aov", "duration"):
            value = value / n
            formula = "amount / observations"
            if intent.metric == "duration":
                value /= 86400
                formula += " / 86400 seconds per day"
            if intent.metric == "reviews" and not 1 <= value <= 5:
                raise Insufficient("Review score outside the five-point scale.")
            value = rounded(value)
        else:
            value = rounded(value)
        rows.append((*row[:-2], value))
        refs.append((idx,))
    return Table(cols, tuple(rows), tuple(refs), formula)
