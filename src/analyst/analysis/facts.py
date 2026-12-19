"""Compile reusable grouped evidence. User text and model SQL never enter this builder."""

import re
from decimal import Decimal

import pandas as pd

from analyst.analysis.intent import LABELS, STATES, STATUSES, Intent


def requested_months(intent: Intent) -> list[str]:
    return [f"{year}-{month:02}" for year in intent.years for month in intent.months]


def previous_month(period: str) -> str:
    return str(pd.Period(period, freq="M") - 1)


def required_months(intent: Intent) -> list[str]:
    requested = requested_months(intent)
    if intent.metric == "growth" and intent.group == "month":
        return sorted(set(requested) | {previous_month(p) for p in requested})
    return requested


def evidence_sql(i: Intent) -> str:
    """Return components, not a guessed answer. One fact row per requested group."""
    if (
        i.metric not in LABELS
        or type(i.min_orders) is not int
        or not 0 <= i.min_orders <= 10**7
        or i.status
        and i.status not in STATUSES
        or i.state
        and i.state not in STATES
        or not 0 <= i.limit <= 100
        or any(type(y) is not int or not 1900 <= y <= 2099 for y in i.years)
        or any(type(m) is not int or not 1 <= m <= 12 for m in i.months)
        or not isinstance(i.threshold, Decimal)
        or not i.threshold.is_finite()
        or not 0 <= i.threshold <= 10**12
    ):
        raise ValueError("Invalid business parameters")
    if i.metric == "retention":
        if (
            len(i.cohort) != 2
            or any(not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", p) for p in i.cohort)
            or i.cohort[0] >= i.cohort[1]
        ):
            raise ValueError("Invalid observation months")
        start, end = i.cohort
        # Establish acquisition against the complete order history before filtering.
        return f"""SELECT COUNT(*) FILTER (WHERE returned=1) AS amount,
                           COUNT(*) AS observations
            FROM (
              SELECT c.customer_unique_id,
                     MAX(CASE WHEN TO_CHAR(o.order_purchase_timestamp,'YYYY-MM')='{end}' THEN 1 ELSE 0 END) AS returned
              FROM orders o JOIN customers c ON c.customer_id=o.customer_id
              WHERE o.order_status='delivered'
              GROUP BY c.customer_unique_id
              HAVING TO_CHAR(MIN(o.order_purchase_timestamp),'YYYY-MM')='{start}'
            ) cohort"""
    group = i.group
    metric = i.metric
    month = "TO_CHAR(o.order_purchase_timestamp, 'YYYY-MM')"
    delivery = "o.order_delivered_customer_date"
    estimate = "o.order_estimated_delivery_date"
    late = f"{delivery}::date > {estimate}::date"
    joins = []
    filters = []
    if i.status:
        filters.append(f"o.order_status = '{i.status}'")
    if i.state or group == "customer_state" or metric in ("customers", "repeat"):
        joins.append("JOIN customers c ON c.customer_id = o.customer_id")
    if i.state:
        filters.append(f"c.customer_state = '{i.state}'")
    if i.years and i.months:
        values = ", ".join(f"'{p}'" for p in required_months(i))
        filters.append(f"{month} IN ({values})")
    elif i.years:
        filters.append(f"EXTRACT(YEAR FROM o.order_purchase_timestamp) = {i.years[0]}")
    elif i.months:
        raise ValueError("A named month needs a year")
    # Deduplicate the order-to-group relationship before joining order-level
    # durations, statuses or reviews. An order may have several lines per group.
    order_grain = group in {"seller", "seller_state", "category"} and metric in {
        "duration",
        "reviews",
        "late",
        "on_time",
        "cancellation",
    }
    if order_grain:
        key, relation = {
            "seller": ("j.seller_id", ""),
            "seller_state": ("s.seller_state", "JOIN sellers s ON s.seller_id=j.seller_id"),
            "category": ("p.product_category_name", "JOIN products p ON p.product_id=j.product_id"),
        }[group]
        if group == "category" and i.english:
            relation += " LEFT JOIN product_category_name_translation t ON t.product_category_name=p.product_category_name"
            key = "COALESCE(t.product_category_name_english,p.product_category_name)"
        joins.append(f"""JOIN (SELECT DISTINCT j.order_id, {key} AS attr
            FROM order_items j {relation} WHERE {key} IS NOT NULL) x ON x.order_id=o.order_id""")
    elif metric == "difference":
        # Collapse each one-to-many relationship independently before matching order IDs.
        joins.append("""JOIN (SELECT order_id, SUM(price)+SUM(freight_value) AS charged
                  FROM order_items GROUP BY order_id) x ON x.order_id=o.order_id""")
    elif metric in ("gmv", "freight", "aov", "growth", "sellers", "products", "items") or group in (
        "category",
        "seller",
        "seller_state",
    ):
        joins.append("JOIN order_items x ON x.order_id=o.order_id")
    if group == "category" and not order_grain:
        joins.append("JOIN products p ON p.product_id=x.product_id")
        filters.append("p.product_category_name IS NOT NULL")
        if i.english:
            joins.append("""LEFT JOIN product_category_name_translation t
                              ON t.product_category_name=p.product_category_name""")
    if group == "seller_state" and not order_grain:
        joins.append("JOIN sellers s ON s.seller_id=x.seller_id")
    if group == "payment_type":
        joins.append("JOIN order_payments b ON b.order_id=o.order_id")
    elif metric in ("difference", "payments"):
        joins.append("""JOIN (SELECT order_id, SUM(payment_value) AS paid
                        FROM order_payments GROUP BY order_id) b ON b.order_id=o.order_id""")
    if metric == "reviews":
        if i.order_weighted:
            joins.append("""JOIN (SELECT order_id, AVG(review_score) AS review_score
                              FROM order_reviews GROUP BY order_id) r ON r.order_id=o.order_id""")
        else:
            joins.append("JOIN order_reviews r ON r.order_id=o.order_id")
    if metric in ("late", "on_time", "duration") or group == "delivery":
        filters.append(f"{delivery} IS NOT NULL")
    if metric in ("late", "on_time") or group == "delivery":
        filters.append(f"{estimate} IS NOT NULL")
    source = "FROM orders o " + " ".join(joins)
    if filters:
        source += " WHERE " + " AND ".join(filters)

    if metric in {"repeat", "sellers"}:
        entity = "c.customer_unique_id" if metric == "repeat" else "x.seller_id"
        minimum = 2 if metric == "repeat" else int(i.threshold)
        source = f"""FROM (SELECT {entity}, COUNT(DISTINCT o.order_id) AS purchases
                    {source} GROUP BY {entity}) entity_orders"""
        numerator = f"COUNT(*) FILTER (WHERE purchases >= {minimum})"
    else:
        numerator = {
            "orders": "COUNT(DISTINCT o.order_id)",
            "products": "COUNT(DISTINCT x.product_id)",
            "items": "COUNT(*)",
            "customers": "COUNT(DISTINCT c.customer_unique_id)",
            "gmv": "SUM(x.price)",
            "growth": "SUM(x.price)",
            "aov": "SUM(x.price)",
            "payments": "SUM(b.payment_value)" if group == "payment_type" else "SUM(b.paid)",
            "freight": "SUM(x.freight_value)",
            "reviews": "SUM(r.review_score)",
            "duration": f"SUM(EXTRACT(EPOCH FROM ({delivery}-o.order_purchase_timestamp)))",
            "late": f"COUNT(*) FILTER (WHERE {late})",
            "on_time": f"COUNT(*) FILTER (WHERE NOT ({late}))",
            "cancellation": "COUNT(*) FILTER (WHERE o.order_status='canceled')",
            "difference": f"COUNT(*) FILTER (WHERE ABS(x.charged-b.paid) > {i.threshold})",
        }[metric]

    dim = {
        "month": month,
        "status": "o.order_status",
        "payment_type": "b.payment_type",
        "year": month,
        "customer_state": "c.customer_state",
        "seller_state": "s.seller_state",
        "seller": "x.seller_id",
        "category": "COALESCE(t.product_category_name_english,p.product_category_name)"
        if i.english
        else "p.product_category_name",
        "delivery": f"CASE WHEN {late} THEN 'late' ELSE 'on_time' END",
        "": "",
    }[group]
    if order_grain:
        dim = "x.attr"
    if metric == "growth" and group not in {"month", "year"}:
        if len(i.years) != 2 or not i.months:
            raise ValueError("Missing comparison windows")
        year = "EXTRACT(YEAR FROM o.order_purchase_timestamp)"
        return f"""SELECT {dim} AS bucket,
           SUM(x.price) FILTER(WHERE {year}={i.years[0]}) AS base_amount,
           SUM(x.price) FILTER(WHERE {year}={i.years[1]}) AS comparison_amount
           {source} GROUP BY 1
           HAVING SUM(x.price) FILTER(WHERE {year}={i.years[0]})>0
           AND SUM(x.price) FILTER(WHERE {year}={i.years[1]})>0
           ORDER BY 1"""
    denominator = "COUNT(DISTINCT o.order_id)" if metric == "aov" else "COUNT(*)"
    cols = (
        f"{dim} AS bucket, " if dim else ""
    ) + f"{numerator} AS amount, {denominator} AS observations"
    sql = f"SELECT {cols} {source}"
    if dim:
        sql += " GROUP BY 1"
        if i.min_orders:
            sql += f" HAVING COUNT(DISTINCT o.order_id)>={i.min_orders}"
        if group in ("month", "year", "delivery"):
            sql += " ORDER BY 1"
        else:
            ordering = (
                f"({numerator})::numeric / NULLIF({denominator},0)"
                if metric in {"aov", "duration", "reviews", "late", "on_time", "cancellation"}
                else "2"
            )
            sql += f" ORDER BY {ordering} {'ASC' if i.ascending else 'DESC'}, 1"
        if i.limit:
            sql += f" LIMIT {int(i.limit)}"
    return sql
