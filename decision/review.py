"""Review the actual PostgreSQL syntax tree and result. Never trust a model's explanation."""

import math
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import sqlglot
from sqlglot import exp

from analyst.analysis.answers import Answer, Claim
from analyst.analysis.calculations import Insufficient, Table, numeric
from analyst.analysis.verification import sources
from analyst.database.schema import TABLES
from insights.measures import Extra

KEYS = {
    "order_id",
    "seller_id",
    "product_id",
    "customer_id",
    "customer_unique_id",
    "product_category_name",
}
MANY = {"order_items", "order_reviews", "order_payments"}


def columns(tree):
    return {c.name.lower() for c in tree.find_all(exp.Column)}


def join_errors(tree):
    errors = []
    for query in tree.find_all(exp.Select):
        direct = [
            ref
            for ref in [
                query.args.get("from_") and query.args["from_"].this,
                *(j.this for j in query.args.get("joins", [])),
            ]
            if isinstance(ref, exp.Table)
        ]
        if len([t for t in direct if t.name in MANY]) > 1:
            errors.append("aggregate_each_fact_before_join")
        for j in query.args.get("joins", []):
            on = j.args.get("on")
            if not on and any(x.name in KEYS for x in j.args.get("using") or []):
                continue
            if not on or on.find(exp.Or):
                errors.append("unverified_join")
                continue
            valid = False
            for eq in on.find_all(exp.EQ):
                a, b = eq.left, eq.right
                if (
                    isinstance(a, exp.Column)
                    and isinstance(b, exp.Column)
                    and a.name == b.name
                    and a.table != b.table
                    and a.table
                    and b.table
                ):
                    # Physical joins must use a declared key. For derived summaries
                    # allow an explicit shared grouping column.
                    valid |= j.this.alias_or_name in {a.table, b.table} and (
                        a.name in KEYS or j.this.name not in TABLES
                    )
            if not valid:
                errors.append("join_key")
    return errors


def predicates(tree):
    """Only positive restrictions, not labels in SELECT or literals in comments."""
    for condition in tree.find_all(exp.Where, exp.Having):
        for item in condition.this.walk():
            if isinstance(item, (exp.EQ, exp.In)) and isinstance(item.this, exp.Column):
                if item.find_ancestor(exp.Not, exp.Or):
                    continue
                for value in item.expressions if isinstance(item, exp.In) else [item.expression]:
                    if isinstance(value, exp.Literal):
                        yield item.this.name.lower(), value.this


def month_check(scope, tree):
    if not scope.years:
        return []
    filters = list(tree.find_all(exp.Where, exp.Having, exp.If))
    fields = set().union(*(columns(f) for f in filters))
    if "order_purchase_timestamp" not in fields and re.search(
        r"purchas|orders? (?:placed|made)", scope.text
    ):
        return ["purchase_timestamp"]
    values = {v.this for f in filters for v in f.find_all(exp.Literal)}
    if not all(any(v.startswith(str(y)) for v in values) for y in scope.years):
        return ["year_filter"]
    if scope.months and len(scope.years) == 1:
        year = scope.years[0]
        months = scope.months
        start = f"{year}-{min(months):02}"
        end = f"{year + int(max(months) == 12)}-{max(months) % 12 + 1:02}"
        calendar = {v[:7] for v in values if re.match(r"\d{4}-\d\d", v)}
        equal_months = {v for v in values if re.fullmatch(r"\d{4}-\d\d", v)}
        # A matching equality, a half-open interval, or explicit extracted months.
        if not (
            {f"{year}-{m:02}" for m in months} == equal_months
            or {start, end} <= calendar
            or (
                all(str(m) in values or f"{m:02}" in values for m in months)
                and tree.find(exp.Extract)
            )
            or (
                "quarter" in tree.sql().lower()
                and len(months) == 3
                and str((months[0] + 2) // 3) in values
            )
        ):
            return ["month_filter"]
    return []


def issues(request, result, draft):
    tree = sqlglot.parse_one(result.executed_sql, read="postgres")
    fields = columns(tree)
    t = request.text
    errors = join_errors(tree) + month_check(request, tree)
    filters = set(predicates(tree))
    if draft.additional_queries_required:
        errors.append("incomplete_query")
    if result.truncated or not result.rows:
        errors.append("incomplete_result")
    if (
        not result.columns
        or len(result.columns) != len(set(result.columns))
        or tuple(s.lower() for s in draft.expected_columns)
        != tuple(s.lower() for s in result.columns)
    ):
        errors.append("unexpected_columns")
    if not tree.find(exp.AggFunc) or tree.find(exp.Union, exp.Intersect, exp.Except):
        errors.append("expected_aggregate")
    if any(
        isinstance(op.left, exp.Literal) or isinstance(op.right, exp.Literal)
        for op in tree.expressions[-1].find_all(exp.Add, exp.Sub)
    ):
        errors.append("unverified_offset")
    if tree.find(exp.Star) and any(
        not isinstance(s.parent, exp.Count) for s in tree.find_all(exp.Star)
    ):
        errors.append("explicit_columns_required")
    if len(tree.expressions) != len(result.columns) or not tree.expressions[-1].find(
        exp.Column, exp.AggFunc
    ):
        errors.append("measure_projection")
    if "review_comment_message" in fields or "review_comment_title" in fields:
        errors.append("free_text_excluded")
    state = {(name, v) for name, v in filters if name in {"customer_state", "seller_state"}}
    if state != {(request.state_field, v) for v in request.states}:
        errors.append("state_filter")
    status = {v for k, v in filters if k == "order_status"}
    financial = re.search(r"\b(gmv|revenue|aov|average order value|sales)\b", t)
    if financial and ("price" not in fields or "delivered" not in status):
        errors.append("delivered_item_revenue")
    if re.search(r"all statuses", t) and status:
        errors.append("unexpected_status_filter")
    if request.statuses and not re.search(
        "rate|share|percent|approval|timestamp|date|late|review points", t
    ):
        if set(request.statuses) != status:
            errors.append("order_status")
    grouped = set().union(*(columns(g) for g in tree.find_all(exp.Group, exp.Distinct)))
    if request.people and "customer_unique_id" not in grouped:
        errors.append("customer_identity")
    if request.seller_city and "seller_city" not in grouped:
        errors.append("seller_city")
    if (
        request.seller_city
        and re.search("how many|distinct|different", t)
        and not any(
            "seller_city" in columns(count) and count.find(exp.Distinct)
            for count in tree.find_all(exp.Count)
        )
        and not tree.find(exp.Group)
    ):
        errors.append("count_distinct_cities")
    if re.search(r"(?:distinct|unique) products?", t) and "product_id" not in grouped:
        errors.append("product_identity")
    if re.search(r"distinct (?:delivered )?orders?", t) and "order_id" not in grouped:
        errors.append("order_identity")
    if re.search(r"\bwithin each (?:delivered )?order|average.*per (?:delivered )?order\b", t):
        if "order_id" not in grouped:
            errors.append("order_weighting")
    if re.search(r"\b(?:at least|more than|above|greater than|below|under|fewer than)\b", t):
        values = {v.this for v in tree.find_all(exp.Literal)}
        for n in re.findall(
            r"(?:at least|more than|above|greater than|below|under|fewer than) (?:brl )?(\d+(?:\.\d+)?)",
            t,
        ):
            if n not in values:
                errors.append("threshold")
    if request.monthly and (len(result.columns) < 2 or not tree.find(exp.Group)):
        errors.append("monthly_grain")
    if request.limit and not re.search("share|combined|together|percent", t):
        if len(result.rows) > request.limit or not tree.args.get("order"):
            errors.append("ranking")
        limit = tree.args.get("limit")
        if not limit or limit.expression.name != str(request.limit):
            errors.append("top_n")
        if tree.args.get("order"):
            descending = bool(tree.args["order"].expressions[0].args["desc"])
            if re.search(r"\b(top|highest|leading|most|largest)\b", t) and not descending:
                errors.append("descending_order")
            if re.search(r"\b(bottom|lowest|fewest|smallest)\b", t) and descending:
                errors.append("ascending_order")
    required = {
        r"payment (?:value|amount)|total paid": "payment_value",
        r"payment (?:method|type)": "payment_type",
        r"\bfreight\b": "freight_value",
        r"review (?:points?|score)|ratings?": "review_score",
        r"distinct products?|unique products?": "product_id",
        r"product categor|categories": "product_category_name",
        r"english categor|english product": "product_category_name_english",
        r"seller id": "seller_id",
        r"customer states?": "customer_state",
        r"seller states?": "seller_state",
        r"product weight|weigh(?:t|ing)": "product_weight_g",
        r"installments?": "payment_installments",
        r"\blate\b|on.time": "order_estimated_delivery_date",
    }
    for pattern, column in required.items():
        if re.search(pattern, t) and column not in fields:
            if column == "freight_value" and re.search("exclud.*freight|without freight", t):
                continue
            errors.append("missing_" + column)
    if re.search(r"\b(?:share|percentage|percent|rate)\b|%", t) and not tree.find(exp.Div, exp.Avg):
        errors.append("ratio")
    if re.search(r"\b(?:average|mean|avg)\b", t) and not tree.find(exp.Avg, exp.Div):
        errors.append("average")
    if (
        re.search(r"\b(?:how many|count of|number of)\b", t)
        and not re.search(
            r"\b(?:higher|lower|more|less|longer|shorter|difference|average|mean|days)\b", t
        )
        and not tree.find(exp.Count, exp.Sum)
    ):
        errors.append("count")
    if re.search(r"\b(?:unique|different|distinct)\b", t) and not tree.find(
        exp.Distinct, exp.Group
    ):
        errors.append("distinct")
    if (
        re.search(
            r"\b(?:by|each|per) (?:customer |seller |product |payment )?(?:state|category|weekday|method|type|city)\b",
            t,
        )
        and len(result.columns) < 2
    ):
        errors.append("grouping")
    if (
        re.search(r"\b(?:largest|maximum|smallest|minimum)\b", t)
        and not re.search("rank|top|bottom|at least|minimum of|first", t)
        and not tree.find(exp.Min, exp.Max, exp.Order)
    ):
        errors.append("extremum")
    return list(dict.fromkeys(errors))


@dataclass(frozen=True)
class Projection(Extra):
    """Checked single measure with one optional dimension and no model-authored prose."""


def materialize(request, result):
    if len(result.columns) not in (1, 2) or not result.rows or result.truncated:
        raise Insufficient("A single measure with at most one dimension is required.")
    if len(result.columns) == 1 and len(result.rows) != 1:
        raise Insufficient("Several measurements require a grouping column.")
    label = result.columns[-1].replace("_", " ").capitalize()
    group = "" if len(result.columns) == 1 else "month" if request.monthly else result.columns[0]
    intent = Projection(
        metric="projection",
        group=group,
        years=request.years,
        months=request.months,
        limit=request.limit,
        title=label,
        units="number",
    )
    rows = []
    claims = []
    for index, row in enumerate(result.rows):
        if len(row) != len(result.columns) or row[-1] is None:
            raise Insufficient("Missing measurement.")
        value = numeric(row[-1])
        if not math.isfinite(float(value)):
            raise Insufficient("Non-finite measurement.")
        if group:
            key = row[0].isoformat() if isinstance(row[0], date) else row[0]
            if not isinstance(key, (str, int)) or isinstance(key, bool) or len(str(key)) > 110:
                raise Insufficient("Unsupported dimension.")
            rows.append((key, row[-1]))
        else:
            rows.append((row[-1],))
        claims.append(
            Claim(
                str(rows[-1][0]) if group else label,
                value if isinstance(row[-1], Decimal) else row[-1],
                "number",
                index,
                (index,),
            )
        )
    if group and len(set(r[0] for r in rows)) != len(rows):
        raise Insufficient("Repeated group keys.")
    table = Table(
        result.columns,
        tuple(rows),
        tuple(c.evidence_rows for c in claims),
        "Each number comes directly from the corresponding aggregate query row.",
    )
    first = rows[0]
    value_text = f"{first[-1]:,}" if isinstance(first[-1], int) else f"{first[-1]:,.2f}"
    msg = (
        f"{label} for {first[0]} was {value_text}. See the full breakdown below."
        if group
        else f"{label} was {value_text}."
    )
    answer = Answer(
        msg,
        (),
        tuple(claims),
        sources(result.executed_sql),
        (),
        ("Checked the SQL and source rows. No independent local formula covers this measure.",),
    )
    return intent, table, answer
