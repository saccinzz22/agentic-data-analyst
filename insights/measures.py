"""Additional measures with explicit source grains and an allowlisted query compiler."""

import re
from dataclasses import dataclass

from analyst.analysis.answers import Answer, Claim
from analyst.analysis.calculations import Insufficient, Table, numeric, rounded
from analyst.analysis.intent import NUMBERS, STATES, STATUSES, Intent, Unclear, period
from analyst.analysis.verification import sources

DIMENSIONS = {
    "city": "c.customer_city",
    "weekday": "EXTRACT(ISODOW FROM o.order_purchase_timestamp)::int",
    "state": "c.customer_state",
}
NULLABLE = {
    "approval": "order_approved_at",
    "delivery": "order_delivered_customer_date",
    "carrier": "order_delivered_carrier_date",
}
FIELDS = {"item price": "x.price", "freight": "x.freight_value", "payment": "p.payment_value"}
ENTITIES = {
    "sellers": "x.seller_id",
    "products": "x.product_id",
    "payment types": "p.payment_type",
    "payments": "p.payment_sequential",
}
NUM = r"(?:\d+|" + "|".join(NUMBERS) + ")"


@dataclass(frozen=True)
class Extra(Intent):
    subject: str = ""
    operation: str = ""
    title: str = ""
    units: str = "count"

    @property
    def label(self):
        return self.title

    @property
    def unit(self):
        return self.units


def quantity(word):
    n = int(word) if word.isdigit() else NUMBERS[word]
    if not 1 <= n <= 100:
        raise Unclear("Use a count between one and 100.")
    return n


def extra(text):
    def has(pattern):
        return bool(re.search(pattern, text))

    def build(
        metric,
        title,
        unit="count",
        subject="",
        group="",
        op="",
        limit=0,
        minimum=0,
        delivered=False,
    ):
        years, months = period(text)
        if (
            len(years) > 1
            or any(y not in (2016, 2017, 2018) for y in years)
            or months
            and not years
        ):
            raise Unclear("Use a single purchase year in the snapshot.")
        if months and (
            (years == (2016,) and min(months) < 9) or (years == (2018,) and max(months) > 10)
        ):
            raise Unclear("Those months are outside the observed period.")
        statuses = [v for v in STATUSES if has(rf"\b{v}\b")]
        if (
            len(statuses) > 1
            or delivered
            and (statuses and statuses != ["delivered"] or has("all statuses"))
        ):
            raise Unclear("This measure uses delivered orders only.")
        status = "delivered" if delivered else next(iter(statuses), "")
        locations = {
            w.upper()
            for w in re.findall(r"\b(?:from|in|for|state|and|or) ([a-z]{2})\b", text)
            if w.upper() in STATES
        }
        if len(locations) > 1:
            raise Unclear("Please choose one state.")
        state = next(iter(locations), "")
        if metric == "directory" and (years or status):
            raise Unclear("The seller registry has no registration dates or order statuses.")
        if has(
            r"\b(?:by|per|each) (?:month|category|seller|quarter|year)\b|\b(?:monthly|except|non-delivered|not delivered|excluding canceled|refunds?|discount|usd|median)\b"
        ):
            raise Unclear("This combination of measure and filters is outside verified coverage.")
        if has(r"\b(?:by|per|each) (?:customer )?(?:state|city|weekday)\b") and not group:
            raise Unclear("Please ask for this measure without a breakdown.")
        if has("seller state") and metric != "directory":
            raise Unclear("Please specify a customer state for this measure.")
        for word in re.findall(r"\b(?:in|from) (?:the )?([a-z]+)\b", text):
            from analyst.analysis.intent import MONTHS

            if (
                word not in MONTHS
                and word.upper() != state
                and word
                not in {
                    "brl",
                    "total",
                    "date",
                    "order",
                    "ascending",
                    "descending",
                    "weekday",
                    "each",
                    "time",
                    "all",
                    "first",
                    "second",
                    "third",
                    "fourth",
                    "delivered",
                    "state",
                    "iso",
                    "percentage",
                    "percent",
                }
            ):
                raise Unclear("Specify the state as a two-letter code or use a purchase period.")
        return Extra(
            metric,
            group,
            years,
            months,
            status,
            state,
            limit,
            has("bottom|lowest|smallest first|fewest|ascending order"),
            min_orders=minimum,
            subject=subject,
            operation=op,
            title=title,
            units=unit,
        )

    if (
        has(r"\b(?:registered|registry|directory|based|located)\b")
        and has(r"\bsellers?\b")
        and has("how many|count|number")
    ):
        return build("directory", "Registered sellers")
    if has(r"\b(?:absent|no|missing|lack\w*|without|not recorded|null|unrecorded)\b") and has(
        "orders?"
    ):
        for key, pattern in (
            ("carrier", "carrier"),
            ("approval", "approval|approved"),
            ("delivery", "customer delivery|delivery date|delivery timestamp|delivered date"),
        ):
            if has(pattern) and not has("promised|estimate|not null|percent|rate"):
                return build("missing", f"Orders missing the {key} timestamp", subject=key)
    star = re.search(r"\b([1-5])[- ]stars?\b|\b(?:score|rating)(?: of| is| =)? ([1-5])\b", text)
    if (
        star
        and has("reviews?|ratings?")
        and has("how many|count|number")
        and not has(r"at least|below|above|or |higher|lower|less|more")
    ):
        score = star[1] or star[2]
        return build("scores", f"Reviews scored {score}", subject=score)
    if star:
        raise Unclear("Please ask for a review count at one exact score.")
    if has("correlation|correlate"):
        if (
            has("delivery (?:duration|time)|days to deliver")
            and has("review|rating")
            and not has("delay|late|spearman")
        ):
            return build(
                "correlation",
                "Pearson correlation of delivery time and order review score",
                "number",
                delivered=True,
            )
        raise Unclear(
            "I can compare delivery duration and order review score using Pearson correlation."
        )
    bound = re.search(r"\b(maximum|minimum|largest|smallest|highest|lowest|max|min)\b", text)
    if (
        bound
        and has("price|freight|payment")
        and not has(
            r"\b(?:states?|cities|sellers?|categor\w*|sum|total|average|per|by|most|threshold|at least)\b"
        )
    ):
        field = "freight" if "freight" in text else "payment" if "payment" in text else "item price"
        op = "MIN" if bound[1] in ("minimum", "smallest", "lowest", "min") else "MAX"
        return build(
            "extreme", ("Minimum " if op == "MIN" else "Maximum ") + field, "BRL", field, op=op
        )
    rank = re.search(r"\b(?:top|bottom|which|highest|lowest) (" + NUM + r")\b", text)
    if (
        rank
        and not has("growth|change|increase|decrease")
        and has("percent|share|%|proportion")
        and has("sales|revenue|gmv")
        and has("sellers?|categor")
    ):
        if has("growth|bottom|lowest|freight|excluding unnamed|each seller|per category"):
            raise Unclear("Specify a top group and its share of delivered item sales.")
        subject = "sellers" if "seller" in text else "categories"
        n = quantity(rank[1])
        return build(
            "share",
            f"Item revenue share of the top {n} {subject}",
            "%",
            subject,
            limit=n,
            delivered=True,
        )
    membership = re.search(
        r"\b(multiple|more than one|at least "
        + NUM
        + r") (?:different |distinct )?(sellers?|products?|payment (?:types?|methods?)|payments?)\b",
        text,
    )
    if membership and has("orders?"):
        if has("percentage|rate|share|customers|by |per |fewer|more than one order"):
            raise Unclear("Use one order metric and one minimum membership count.")
        threshold = (
            quantity(membership[1].split()[-1]) if membership[1].startswith("at least") else 2
        )
        key = membership[2].replace("method", "type").rstrip("s") + "s"
        if has("average order value|aov|average item revenue"):
            return build(
                "qualified_aov",
                "Average qualifying order value",
                "BRL",
                key,
                minimum=threshold,
                delivered=True,
            )
        if has("count|how many|number") and not has("value|revenue"):
            return build("qualified", "Qualifying orders", subject=key, minimum=threshold)
        raise Unclear("Ask for the number of qualifying orders or their average order value.")
    if has(r"\bcit(?:y|ies)\b|weekday|day of (?:the )?week"):
        dim = "city" if has(r"\bcit(?:y|ies)\b") else "weekday"
        if has(
            "seller|product|each month|growth|freight|payment|percentage|review|median|quarterly"
        ):
            raise Unclear("Choose a single customer city or weekday breakdown.")
        if dim == "city" and not rank:
            raise Unclear("Specify how many customer cities to return.")
        if dim == "weekday" and rank:
            raise Unclear("Weekday results use ISO calendar order.")
        n = quantity(rank[1]) if rank else 0
        for measure, title, unit, pattern in [
            ("aov", "Average order value", "BRL", "average order value|aov"),
            ("gmv", "Delivered item revenue", "BRL", "sales|revenue|gmv"),
            (
                "customers",
                "Unique customers",
                "count",
                "unique (?:people|customers|buyers)|distinct (?:customers|buyers)",
            ),
            ("orders", "Orders", "count", r"\borders?\b"),
        ]:
            if has(pattern):
                return build(
                    "breakdown", title, unit, measure, dim, limit=n, delivered=unit == "BRL"
                )
        raise Unclear("Choose order count, unique customers, item revenue or order value.")
    return None


def sql_for(i: Extra):
    # No SQL fragments come from the original question.
    if (
        i.state
        and i.state not in STATES
        or i.status
        and i.status not in STATUSES
        or any(type(y) is not int or not 2016 <= y <= 2018 for y in i.years)
        or any(type(m) is not int or not 1 <= m <= 12 for m in i.months)
        or any(type(n) is not int or not 0 <= n <= 100 for n in (i.limit, i.min_orders))
    ):
        raise ValueError("Invalid filters")
    if i.metric == "directory":
        return "SELECT COUNT(*) AS amount FROM sellers" + (
            f" WHERE seller_state='{i.state}'" if i.state else ""
        )
    where = []
    joins = []
    if i.years:
        where.append(f"EXTRACT(YEAR FROM o.order_purchase_timestamp)={i.years[0]}")
    if i.months:
        where.append(
            "EXTRACT(MONTH FROM o.order_purchase_timestamp) IN ("
            + ",".join(map(str, i.months))
            + ")"
        )
    if i.status:
        where.append(f"o.order_status='{i.status}'")
    if i.state or i.group == "city" or i.subject == "customers":
        joins.append("JOIN customers c ON c.customer_id=o.customer_id")
    if i.state:
        where.append(f"c.customer_state='{i.state}'")
    item = "JOIN order_items x ON x.order_id=o.order_id"
    payment = "JOIN order_payments p ON p.order_id=o.order_id"

    def query(expr):
        return (
            f"SELECT {expr} FROM orders o "
            + " ".join(joins)
            + (" WHERE " + " AND ".join(where) if where else "")
        )

    if i.metric == "missing":
        where.append("o." + NULLABLE[i.subject] + " IS NULL")
        return query("COUNT(*) AS amount")
    if i.metric == "scores" and i.subject in {"1", "2", "3", "4", "5"}:
        joins.append("JOIN order_reviews r ON r.order_id=o.order_id")
        where.append("r.review_score=" + i.subject)
        return query("COUNT(*) AS amount")
    if i.metric == "extreme" and i.operation in {"MIN", "MAX"}:
        joins.append(payment if i.subject == "payment" else item)
        return query(f"{i.operation}({FIELDS[i.subject]}) AS amount")
    if i.metric == "correlation":
        joins.append(
            "JOIN (SELECT order_id,AVG(review_score) AS score FROM order_reviews GROUP BY order_id) r ON r.order_id=o.order_id"
        )
        where.append("o.order_delivered_customer_date IS NOT NULL")
        return query(
            "CORR(EXTRACT(EPOCH FROM (o.order_delivered_customer_date-o.order_purchase_timestamp)),r.score) AS amount,COUNT(*) AS observations"
        )
    if i.metric in ("qualified", "qualified_aov"):
        joins.append(payment if i.subject.startswith("payment") else item)
        eligible = (
            query("o.order_id")
            + f" GROUP BY o.order_id HAVING COUNT(DISTINCT {ENTITIES[i.subject]})>={i.min_orders}"
        )
        if i.metric == "qualified":
            return f"SELECT COUNT(*) AS amount FROM ({eligible}) eligible"
        return f"SELECT SUM(price) AS amount,COUNT(DISTINCT order_id) AS observations FROM order_items WHERE order_id IN ({eligible})"
    if i.metric == "share":
        joins.append(item)
        key = "x.seller_id"
        if i.subject == "categories":
            joins.append("JOIN products p ON p.product_id=x.product_id")
            key = "p.product_category_name"
        base = query(f"{key} AS label,SUM(x.price) AS revenue") + " GROUP BY 1"
        return f"""WITH totals AS ({base}), leaders AS
          (SELECT revenue FROM totals WHERE label IS NOT NULL ORDER BY revenue DESC,label LIMIT {i.limit})
          SELECT SUM(revenue) AS amount,(SELECT SUM(revenue) FROM totals) AS total FROM leaders"""
    if i.metric == "breakdown":
        if i.subject in ("aov", "gmv"):
            joins.append(item)
        expr = {
            "orders": "COUNT(*)",
            "customers": "COUNT(DISTINCT c.customer_unique_id)",
            "gmv": "SUM(x.price)",
            "aov": "SUM(x.price)/COUNT(DISTINCT o.order_id)",
        }[i.subject]
        order = "1" if i.group == "weekday" else ("2 ASC,1" if i.ascending else "2 DESC,1")
        return (
            query(f"{DIMENSIONS[i.group]} AS bucket,{expr} AS amount")
            + " GROUP BY 1 ORDER BY "
            + order
            + (f" LIMIT {i.limit}" if i.limit else "")
        )
    raise ValueError("Invalid measure")


def compute(i, e):
    schema = {
        "breakdown": ("bucket", "amount"),
        "qualified_aov": ("amount", "observations"),
        "share": ("amount", "total"),
        "correlation": ("amount", "observations"),
    }.get(i.metric, ("amount",))
    if (
        e.truncated
        or e.columns != schema
        or (not i.group and len(e.rows) != 1)
        or (i.group and len({r[0] for r in e.rows}) != len(e.rows))
    ):
        raise Insufficient("The expected result shape was not returned.")
    if i.group == "weekday" and any(type(r[0]) is not int or not 1 <= r[0] <= 7 for r in e.rows):
        raise Insufficient("Invalid ISO weekday.")
    if i.group == "weekday" and [r[0] for r in e.rows] != sorted(r[0] for r in e.rows):
        raise Insufficient("Weekdays must be in ISO order.")
    if i.group == "city" and len(e.rows) > i.limit:
        raise Insufficient("Too many cities.")
    rows = []
    links = []
    formula = {
        "qualified_aov": "amount / observations",
        "share": "100 × amount / total",
        "correlation": "Pearson r across paired orders",
    }.get(i.metric, "amount")
    for index, row in enumerate(e.rows):
        raw = row[schema.index("amount")]
        if raw is None and not i.group:
            continue
        val = numeric(raw)
        if i.metric == "correlation":
            if abs(val) > 1 or row[1] < 2:
                raise Insufficient("Invalid correlation.")
        elif val < 0:
            raise Insufficient("Negative amount.")
        if i.metric in ("share", "qualified_aov"):
            base = numeric(row[1])
            if base <= 0 or (i.metric == "share" and val > base):
                raise Insufficient("Invalid denominator.")
            val = val * (100 if i.metric == "share" else 1) / base
        if i.unit == "count" and val != int(val):
            raise Insufficient("Invalid count.")
        rows.append(
            (*(row[:1] if i.group else ()), int(val) if i.unit == "count" else rounded(val))
        )
        links.append((index,))
    columns = ((i.group,) if i.group else ()) + ((i.subject if i.group else i.metric),)
    table = Table(columns, tuple(rows), tuple(links), formula)
    claims = tuple(
        Claim(str(r[0]) if i.group else i.label, r[-1], i.unit, n, links[n])
        for n, r in enumerate(rows)
    )
    assumptions = []
    if i.status:
        assumptions.append(f"Order status is {i.status}.")
    if i.years:
        assumptions.append(
            f"Purchase year {i.years[0]}"
            + (f", months {', '.join(map(str, i.months))}" if i.months else "")
            + "."
        )
    if i.state:
        assumptions.append(
            ("Seller" if i.metric == "directory" else "Customer") + f" state is {i.state}."
        )
    if i.min_orders:
        assumptions.append(f"At least {i.min_orders} distinct {i.subject} per order.")
    if i.group == "weekday":
        assumptions.append("ISO weekday 1 is Monday. Only observed days are shown.")
    if i.group == "city":
        assumptions.append("Matching city names are combined.")
    if i.metric == "share":
        assumptions.append(
            "The denominator includes all delivered item prices, including unnamed items."
        )
    if i.subject in ("aov", "gmv") or i.metric in ("share", "qualified_aov"):
        assumptions.append("Delivered item prices exclude freight.")
    if i.metric == "correlation":
        assumptions.append(
            "One mean score per order with a known delivery date. Association alone cannot establish causation."
        )
    if not claims:
        message = "No qualifying evidence supports an estimate."
    elif not i.group:
        message = (
            f"{i.label} was {claims[0].display}."
            if i.unit != "count"
            else f"{claims[0].display} {i.label.lower()}."
        )
    else:
        lead = sorted(claims, key=lambda c: c.value, reverse=not i.ascending)[0]
        message = f"{i.label} {'were' if i.unit == 'count' else 'was'} {'lowest' if i.ascending else 'highest'} for {i.group} {lead.label} ({lead.display})."
    limits = (
        ("The snapshot has partial boundary years.",)
        if i.years != (2017,) and i.metric != "directory"
        else ()
    )
    return table, Answer(message, (), claims, sources(e.executed_sql), tuple(assumptions), limits)
