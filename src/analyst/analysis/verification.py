"""Compare an untrusted SQL draft with independent database components and their grain."""

from decimal import Decimal

import sqlglot
from sqlglot import exp

from analyst.analysis.calculations import Insufficient, Table, numeric
from analyst.analysis.intent import Intent
from analyst.database.connection import Result
from analyst.database.schema import TABLES


def sources(sql: str) -> tuple[str, ...]:
    tree = sqlglot.parse_one(sql, read="postgres")
    return tuple(sorted({t.name.lower() for t in tree.find_all(exp.Table)} & TABLES.keys()))


def compare_candidate(
    intent: Intent, candidate: Result, table: Table, expected_columns=()
) -> list[str]:
    issues = []
    if candidate.truncated:
        issues.append("truncated")
    if expected_columns and tuple(c.casefold() for c in expected_columns) != tuple(
        c.casefold() for c in candidate.columns
    ):
        issues.append("unexpected_columns")
    if len(set(candidate.columns)) != len(candidate.columns) or len(candidate.columns) != len(
        table.columns
    ):
        issues.append("column_grain")
    if not candidate.rows and table.rows:
        issues.append("unexpected_empty")
    if len(candidate.rows) != len(table.rows):
        issues.append("row_grain")
    if not candidate.rows and not table.rows:
        return issues
    tree = sqlglot.parse_one(candidate.executed_sql, read="postgres")
    names = {c.name.lower() for c in tree.find_all(exp.Column)}
    if not tree.find(exp.AggFunc):
        issues.append("missing_aggregation")
    if intent.status and not any(
        literal.is_string and literal.this == intent.status
        for literal in tree.find_all(exp.Literal)
    ):
        issues.append("status_filter")
    if intent.metric in ("customers", "repeat") and "customer_unique_id" not in names:
        issues.append("customer_identity")
    if intent.metric == "difference":
        # Two independent aggregates are required even if today’s amounts happen to agree.
        if sum(bool(q.args.get("group")) for q in tree.find_all(exp.Select)) < 2:
            issues.append("possible_join_multiplication")
    if intent.metric == "aov" and any(
        d.left.find(exp.Avg) or isinstance(d.left, exp.Avg) for d in tree.find_all(exp.Div)
    ):
        issues.append("double_division")
    if intent.years and "order_purchase_timestamp" not in names:
        issues.append("purchase_period")
    if intent.group == "category" and "product_category_name" not in names:
        issues.append("category_grain")
    for actual, expected in zip(candidate.rows, table.rows, strict=False):
        if actual[:-1] != expected[:-1]:
            issues.append("period_or_group_order")
        try:
            tolerance = Decimal(0) if intent.unit == "count" else Decimal("0.005")
            if not actual or abs(numeric(actual[-1]) - numeric(expected[-1])) > tolerance:
                issues.append("value_mismatch")
        except Insufficient:
            issues.append("invalid_numeric")
    return list(dict.fromkeys(issues))
