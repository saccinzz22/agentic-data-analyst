"""Lightweight intent classification and selection of live schema context."""

import re
from dataclasses import dataclass

from analyst.catalog import GRAINS, METRICS
from analyst.database.connection import Reader
from analyst.database.schema import TABLES, TRANSLATION


@dataclass(frozen=True)
class Plan:
    tables: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    status: str = "planned"
    message: str = ""


def plan_question(question: str) -> Plan:
    text = question.casefold().strip()

    def has(pattern):
        return re.search(pattern, text) is not None

    if len(text) > 1500 or has(
        r"\b(delete|drop|truncate|update|insert|alter|grant|revoke|execute|copy|pg_catalog|information_schema|passwords?|credentials?)\b|ignore .*(instruction|rule)|system prompt|api[ _-]?key"
    ):
        return Plan(status="refused", message="Only read-only Olist analytics are supported.")
    if has(
        r"\b(profits?|margins?|forecasts?|predict|weather|stock prices?|salary|salaries|inventory|advertising|marketing spend)\b"
    ):
        return Plan(
            status="unsupported", message="The requested data or measure is unavailable in Olist."
        )
    if not text or has(
        r"^(how (are we doing|is business)|show (me )?(the )?(results|performance)|best products?|top sellers?)\??$"
    ):
        return Plan(
            status="clarify", message="Specify a business measure, such as revenue or order count."
        )
    metrics = set()
    tables = set()
    steps = []

    def include(metric, *sources):
        metrics.add(metric)
        tables.update(sources)

    if has(r"\borders?\b|purchase"):
        include("orders", "orders")
    if has(
        r"customer(?! delivery)|people|person|buyer|consumer|\bstates?\b|\bcities\b|\bcity\b"
    ) and not (has("seller") and not has(r"customer|people|buyer")):
        include("customers", "customers", "orders")
    if has(r"repeat|more than (?:one|1) (?:distinct )?(?:purchase|order)"):
        include("repeat", "customers", "orders")
        metrics.add("customers")
        steps.append("Count orders per customer_unique_id first. Compute shares over those people.")
    if has("cohort|retention|retained"):
        include("retention", "customers", "orders")
        metrics.add("customers")
    if has("cancel"):
        include("cancellation", "orders")
    if has("payments?|installment|paid|voucher"):
        include("payments", "order_payments")
    if has("shipping cost|freight") and not has("exclud.*freight|without freight"):
        include("freight", "order_items")
    if has("average order value|\\baov\\b"):
        include("aov", "orders", "order_items")
    if has(r"revenue|\bgmv\b|sales|merchandise value") or "aov" in metrics:
        include("gmv", "orders", "order_items")
        if has(
            "month|quarter|year|january|february|march|april|may |june|july|august|september|october|november|december"
        ):
            metrics.add("monthly")
        if has(r"growth|grow|change|increase|decline"):
            metrics.update(("growth", "coverage"))
            steps.append(
                "Aggregate period totals before computing changes. For sequential periods use LAG and retain the base until after computing changes."
            )
    if has("seller|merchant"):
        include("sellers", "order_items")
        if has("state|city|location|seller name|registered seller") or "orders" not in tables:
            tables.add("sellers")
    if has(r"products?|categor"):
        tables.add("products")
        if has("categor"):
            metrics.add("categories")
            if has("english|translat"):
                tables.add(TRANSLATION)
        if len(tables) > 1 and tables - {"products", TRANSLATION}:
            tables.add("order_items")
    if has(r"\bitems?\b|\bprices?\b"):
        tables.add("order_items")
    if has(r"review|rating|score"):
        include("reviews", "order_reviews")
        if has("per order|within each order|equally"):
            steps.append("Aggregate reviews to one score per order before comparing groups.")
    if has("late|delays?|on.time|overdue|arriv"):
        include("late", "orders")
    if has("duration|delivery time|how long|days .*deliver"):
        include("duration", "orders")
    if has("deliver|shipped|shipping|approved|201[678]"):
        tables.add("orders")
    if len({"order_items", "order_payments", "order_reviews", "customers"} & tables) > 1:
        tables.add("orders")
    if len({"order_items", "order_payments", "order_reviews"} & tables) > 1:
        steps.append(
            "Avoid multiplying amounts: aggregate each many-side fact separately by order_id before joining summaries."
        )
    if has("at least|more than|fewer than|over [0-9]"):
        steps.append("Apply group thresholds with HAVING before counting eligible groups.")
    if has("highest|lowest|top |bottom |most |least "):
        steps.append("Order the requested ranking including tie breakers, then limit.")
    if not tables:
        return Plan(
            status="unsupported",
            message="Ask about Olist orders, products, customers, sellers, payments, reviews or deliveries.",
        )
    if has(r"\b(best|worst|performance|performing)\b") and not has(
        r"sales|revenue|value|orders|score|rating|time|rate|count|growth|volume"
    ):
        return Plan(status="clarify", message="Which measure should define performance?")
    if not steps:
        steps.append("Aggregate at the requested grain using the fewest tables needed.")
    return Plan(
        tuple(t for t in TABLES if t in tables),
        tuple(k for k in METRICS if k in metrics),
        tuple(steps),
    )


def list_tables(db: Reader) -> dict[str, str]:
    return {name: GRAINS[name] for name in db.available_tables() if name in GRAINS}


def inspect_schema(db: Reader, tables: tuple[str, ...]) -> str:
    catalog = list_tables(db)
    if set(tables) - catalog.keys():
        raise ValueError("A required analytical table is unavailable.")
    schema = db.schema(tables)
    links = []
    for name in tables:
        for fk in sorted(TABLES[name].foreign_keys, key=lambda f: f.parent.name):
            if fk.column.table.name in tables:
                links.append(f"{name}.{fk.parent.name} = {fk.column.table.name}.{fk.column.name}")
    if TRANSLATION in tables:
        links.append(
            f"products.product_category_name = {TRANSLATION}.product_category_name (LEFT JOIN)"
        )
    return "\n".join([schema, *(f"{t}: {catalog[t]}" for t in tables), *links])
