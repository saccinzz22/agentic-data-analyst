"""Small, explicit business vocabulary. No benchmark data, SQL or generated code."""

import calendar
import re
from dataclasses import dataclass
from decimal import Decimal

from analyst.agent.planning import Plan

LABELS = {
    "orders": ("Orders", "count"),
    "products": ("Distinct products", "count"),
    "items": ("Order items", "count"),
    "retention": ("Delivered customer retention", "%"),
    "customers": ("Unique customers", "count"),
    "sellers": ("Sellers meeting the order threshold", "count"),
    "gmv": ("Delivered item revenue", "BRL"),
    "freight": ("Freight", "BRL"),
    "payments": ("Payment value", "BRL"),
    "aov": ("Average order value", "BRL"),
    "growth": ("Item revenue growth", "%"),
    "cancellation": ("Cancellation rate", "%"),
    "repeat": ("Repeat customer rate", "%"),
    "duration": ("Average delivery duration", "days"),
    "late": ("Late delivery rate", "%"),
    "on_time": ("On-time delivery rate", "%"),
    "reviews": ("Average review score", "score"),
    "difference": ("Orders with a payment discrepancy", "count"),
}

MONTHS = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
MONTHS.update({n[:3]: i for n, i in MONTHS.items()})
NUMBERS = {
    s: i for i, s in enumerate("zero one two three four five six seven eight nine ten".split())
}
STATES = set(
    "AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split()
)
STATUSES = (
    "delivered",
    "shipped",
    "canceled",
    "unavailable",
    "invoiced",
    "processing",
    "created",
    "approved",
)


@dataclass(frozen=True)
class Intent:
    metric: str
    group: str = ""
    years: tuple[int, ...] = ()
    months: tuple[int, ...] = ()
    status: str = ""
    state: str = ""
    limit: int = 0
    ascending: bool = False
    english: bool = False
    threshold: Decimal = Decimal(0)
    order_weighted: bool = False
    min_orders: int = 0
    cohort: tuple[str, ...] = ()

    @property
    def unit(self):
        return LABELS[self.metric][1]

    @property
    def label(self):
        return LABELS[self.metric][0]


class Unclear(ValueError):
    """A constraint would be lost by the deterministic path."""


def period(text: str):
    years = tuple(dict.fromkeys(int(s) for s in re.findall(r"\b(?:19|20)\d{2}\b", text)))
    # A stated base month belongs to the calculation, not the requested output window.
    window = re.split(r"\b(?:using|with)\s+\w+\s+as\s+(?:the\s+)?(?:first\s+)?base", text)[0]
    names = [MONTHS[token] for token in re.findall(r"\b[a-z]+\b", window) if token in MONTHS]
    nums = [int(n) for n in re.findall(r"\b\d{4}-(\d\d)\b", window)]
    if any(m not in range(1, 13) for m in nums):
        raise Unclear("Use a month between January and December.")
    months = tuple(dict.fromkeys(names + nums))
    quarters = re.findall(r"\bq(\d+)\b|\b(first|second|third|fourth) quarter\b", text)
    if quarters:
        if len(set(quarters)) > 1 or months:
            raise Unclear("Choose one quarter or a range of months.")
        digit, ordinal = quarters[0]
        number = int(digit) if digit else ("first", "second", "third", "fourth").index(ordinal) + 1
        if not 1 <= number <= 4:
            raise Unclear("Use Q1 through Q4.")
        start = number * 3 - 2
        months = tuple(range(start, start + 3))
    elif re.search(r"\b(?:quarters?|half|halves|semester|h[12])\b", text):
        raise Unclear("Specify calendar months or one quarter.")
    if len(months) == 2 and re.search(r"through|\bto\b|[–—]|[a-z]-[a-z]", window):
        if months[0] > months[1]:
            raise Unclear("Use a period within one calendar year.")
        months = tuple(range(months[0], months[1] + 1))
    if len(years) == 2 and len(names) > 1:
        if len(names) % 2 or names[: len(names) // 2] != names[len(names) // 2 :]:
            raise Unclear("Choose the same months in each year.")
    if len(years) > 2:
        raise Unclear("Use comparable windows in at most two years.")
    if re.search(
        r"\b\d{4}-\d\d-\d\d|\b(?:since|before|after|yesterday|today|last|past|previous|week|daily|weekly)\b",
        text,
    ):
        raise Unclear("Specify a calendar month, quarter or year for verified reporting.")
    return years, months


def cohort_intent(text: str):
    """Resolve a first-ever purchase cohort and one later observation month."""
    matches = re.findall(r"\b([a-z]+) (20\d{2})\b|\b(20\d{2})-(\d\d)\b", text)
    periods = []
    for name, year, iso_year, month in matches:
        if name in MONTHS:
            periods.append(f"{year}-{MONTHS[name]:02}")
        elif month and 1 <= int(month) <= 12:
            periods.append(f"{iso_year}-{month}")
    if len(periods) != 2 or not "2016-10" <= periods[0] < periods[1] <= "2018-07":
        raise Unclear(
            "Specify a first purchase month and a later complete month, including both years."
        )
    if re.search(
        r"\b(?:state|seller|category|city|product|canceled|shipped|all statuses|before|after|by|within)\b",
        text,
    ):
        return None
    if any(word.upper() in STATES for word in re.findall(r"\b(?:in|from|for) ([a-z]{2})\b", text)):
        return None
    if not re.search(r"percent|%|rate|fraction|share|retention", text):
        return None
    return Intent("retention", status="delivered", cohort=tuple(periods))


def interpret(question: str, plan: Plan) -> Intent | None:
    if plan.status != "planned":
        return None
    text = " ".join(question.casefold().replace("cancelled", "canceled").split())
    metrics = set(plan.metrics)

    def has(pattern):
        return bool(re.search(pattern, text))

    if has(
        r"\b(?:cohort|retention|retained)\b|first (?:ever )?(?:delivered )?(?:purchase|order).*\b(?:another|again|repeat|also)\b"
    ):
        return cohort_intent(text)
    # Resolve common vocabulary before looking for measures, attributes and constraints.
    text = re.sub(
        r"\b(?:order volume|volume of orders|order totals? by count)\b", "order count", text
    )
    text = re.sub(r"\b(?:turnover|item sales|merchandise sales)\b", "revenue", text)
    text = re.sub(
        r"\b(?:rank|show|list|give)(?: me)? (?:the )?(\d+|"
        + "|".join(NUMBERS)
        + r")\b(?= (?:customer |product |seller |named )?(?:states|categories|sellers)\b)",
        r"which \1",
        text,
    )
    text = re.sub(r"\b(?:customers|buyers) (?:in|from) (?=[a-z]{2}\b)", "", text)
    if has(r"\brevenue\b"):
        metrics.add("gmv")
    if has(r"\border count\b"):
        metrics.add("orders")
    if has(r"\b(?:delivery|shipping) (?:duration|time|days)\b"):
        metrics.add("duration")
    if has(r"\b(?:delayed|tardy|lateness)\b"):
        metrics.add("late")
    # Pull a minimum support constraint out of the measure expression.
    support = re.search(
        r"\b(?:at least|minimum of) (\d+) (?:distinct )?(?:delivered )?orders?\b", text
    )
    min_orders = 0
    if support and not has(r"how many sellers|number of sellers|count sellers"):
        min_orders = int(support[1])
        if not 1 <= min_orders <= 10**7:
            raise Unclear("Choose a positive minimum number of orders.")
        text = (
            text[: support.start()]
            + ("delivered orders" if "delivered" in support[0] else "orders")
            + text[support.end() :]
        )
    # Refuse unsupported grains and ambiguous combinations instead of discarding them.
    if (
        has(
            r"\b(?:annual|yearly|quarterly|hourly|hours?|by (?:year|product id|day|week|quarter)|per (?:year|product|day)|each (?:year|day))\b"
        )
        and "growth" not in metrics
    ):
        return None
    if has(
        r"\b(?:only|exclude|excluding|without)\s+(?:the\s+)?(?:state|seller|customer|orders? from|category|products?)\b"
    ):
        return None
    if has(
        r"\b(?:non[- ]?|not |excluding |except )(?:delivered|shipped|approved|invoiced|processing|created|canceled|unavailable)\b"
        r"|\b(?:each|every|by|per|for (?:the|a)) (?:individual )?(?:customer|buyer|product|person|user)s?\b(?! (?:states?|categor(?:y|ies))\b)"
        r"|\b(?:new|returning|first.time|existing|repeat|loyal) (?:buyers?|customers?)\b(?! (?:rate|percentage))"
        r"|\b(?:where|whose|with id|excluding all|within|between \d+ and \d+ days)\b(?! each order)"
    ):
        return None
    if has(r"\b(?:past|last|previous|next)\s+(?:\w+\s+)?(?:year|quarter|month|week|day)s?\b"):
        raise Unclear("Use specific calendar dates from the historical snapshot.")
    if "retention" in metrics or has(r"\b(?:cohort|retained|per item|largest order)\b"):
        return None
    request = re.split(r"\b(?:return|provide|give)\b", text, maxsplit=1)[0]
    if re.search(
        r"\b(?:and|versus|vs)\s+(?:total |average )?(?:orders|customers|sales|revenue|reviews|payments|freight|aov|gmv)\b",
        request,
    ) and not has("discrepan|differ|mismatch"):
        return None
    # Unknown filters or combined measures must never be silently dropped.
    if has(
        r"\b(median|quantile|percentile|minimum|maximum|variance|distribution|correlation|per day|per week|city|cities|zip|region|currency conversion|usd|discount|installments?|vouchers?|credit card|debit card|excluding canceled|except|without orders|not delivered)\b"
        r"|\b(?:refunds?|refunded|returns|returned|chargebacks?|exchange[s]?|international|unpaid)\b"
    ):
        return None
    if has(r"\b(including|plus|with) freight\b") and "payments" not in metrics:
        return None
    if (
        has(
            r"\b(?:for|in|from|where)\s+(?:seller|customer|category|product)\s+(?!states?\b|delivery\b|categories\b)"
        )
        or has(r"['\"][a-z]+['\"]")
        and "reviews" not in metrics
    ):
        return None
    percent = has(r"percent|\brate\b|share|%|fraction|proportion")
    threshold = Decimal(0)
    if has(r"\b(?:distinct|unique) (?:product(?:s| ids?)|skus?)\b") and not percent:
        if has(r"catalog|catalogue|registered|listed|unsold|never sold|average|mean"):
            return None
        metric = "products"
    elif has(r"\b(?:how many|count|number of|total) (?:order |line )?items?\b") and not has(
        r"revenue|price|value|freight|sales|average"
    ):
        metric = "items"
    elif {"payments", "freight"} <= metrics and has("differ|mismatch|discrepan"):
        match = re.search(r"(?:more than|greater than|over|>)\s*(?:brl\s*)?(\d+(?:\.\d+)?)", text)
        if not match or not has("absolute|magnitude") or not has("order"):
            return None
        threshold = Decimal(match[1])
        metric = "difference"
    elif "sellers" in metrics and has("how many sellers|number of sellers|count sellers"):
        match = re.search(
            r"(?:at least|>=)\s*(\d+)\s+(?:distinct\s+)?(?:delivered\s+)?orders?", text
        )
        if not match:
            return None
        threshold = Decimal(match[1])
        metric = "sellers"
    elif "reviews" in metrics and has(r"avg|average|mean"):
        metric = "reviews"
    elif "repeat" in metrics and percent:
        metric = "repeat"
    elif "late" in metrics and percent:
        on_time = has(r"\bon[- ]time\b")
        late = has(r"\b(?:late|delayed|overdue|delays?|tardy|lateness)\b")
        if late == on_time:
            return None
        metric = "on_time" if on_time else "late"
    elif "cancellation" in metrics and percent:
        metric = "cancellation"
    elif "duration" in metrics and has("average|mean|avg"):
        metric = "duration"
    elif "growth" in metrics and percent:
        metric = "growth"
    elif "aov" in metrics:
        metric = "aov"
    elif has(
        r"average|\bavg\b|mean|percent|\brate\b|share|ratio|growth|change|difference|more than|less than|at least|%"
    ):
        return None
    elif "gmv" in metrics:
        metric = "gmv"
    elif "payments" in metrics and has("amount|value|sum|total payments|total paid"):
        metric = "payments"
    elif "freight" in metrics:
        metric = "freight"
    elif "customers" in metrics and has(
        r"(distinct|unique) (people|customers|buyers|individuals)|how many (customers|people|buyers)|number of (customers|buyers)"
    ):
        metric = "customers"
    elif "orders" in metrics and has(
        r"how many|number|count|total|most|fewest|orders by|orders per"
    ):
        metric = "orders"
    else:
        return None

    if metric != "difference" and len({"payments", "gmv", "reviews", "freight"} & metrics) > 1:
        return None
    if metric in {"orders", "customers"} and metrics & {"payments", "reviews", "repeat"}:
        return None
    if metric not in {"difference", "sellers"}:
        # Strip the supported numeric arguments. A leftover number may be a price,
        # order ID, day, quantity or threshold that the compiler cannot preserve.
        residual = re.sub(
            r"\b(?:19|20)\d{2}(?:-\d\d)?\b|\bq\d+\b"
            r"|\b(?:top|bottom|which|highest|lowest) \d+\b"
            r"|\b(?:2 decimal(?:s| places)?|more than 1 (?:distinct )?(?:order|purchase)s?)\b",
            "",
            text,
        )
        if (
            re.search(r"\d|[<>]=?", residual)
            or has(
                r"\b(?:above|below|at least|at most|over|under|more than|less than) (?:brl )?\d+"
            )
            and metric != "repeat"
        ):
            return None
    years, months = period(text)
    if any(y < 2016 or y > 2018 for y in years):
        raise Unclear("The Olist purchase snapshot runs from September 2016 through October 2018.")
    if months and any(
        (y == 2016 and min(months) < 9) or (y == 2018 and max(months) > 10) for y in years
    ):
        raise Unclear("The selected months lie outside the purchase snapshot.")
    filters = [s for s in STATUSES if has(rf"\b{s}\b")]
    if len(filters) > 1:
        return None
    status = filters[0] if filters else ""
    if metric == "cancellation":
        if status and status != "canceled":
            return None
        status = ""
    if metric in {"gmv", "growth", "aov", "duration", "late", "on_time"} or (
        metric == "reviews" and "late" in metrics
    ):
        if (status and status != "delivered") or has("all statuses"):
            raise Unclear("This metric is defined on delivered orders only.")
        status = "delivered"
    if metric in {"orders", "items", "customers", "products"} and has(
        r"\b(?:sum of prices|including freight|per order|line count|at most|at least one|no reviews|never purchased)\b"
    ):
        return None
    if metric == "customers" and has("repeat|returning|retention|more than"):
        return None
    if metric not in {"reviews", "late", "on_time"} and "late" in metrics:
        return None
    if metric == "reviews" and has(r"\b(?:non|not|below|above|less|higher|better|greater)\b"):
        return None
    if has("seller state") and has(r"\b(?:in|from|for) [a-z]{2}\b"):
        return None
    states = {
        word.upper()
        for word in re.findall(r"\b(?:in|from|for|state(?: of)?|and|or)\s+([a-z]{2})\b", text)
        if word.upper() in STATES
    }
    if len(states) > 1:
        raise Unclear("Choose one customer state or request a state breakdown.")
    state = next(iter(states), "")
    if (
        has(r"\bstate (?:of |is |code is )?[a-z]+\b")
        and not state
        and not has(r"\bstate (?:code|and|with|by|had|has|in|of purchase)\b")
    ):
        return None
    # Refuse unidentified geography, payment types and category filters.
    qualifiers = set(
        (
            "all both each a brl orders order purchase calendar chronological total date largest smallest highest lowest percent percentages percentage top bottom "
            "fractional days hours absolute at late on ascending descending q first second third fourth"
        ).split()
    )
    for word in re.findall(r"\b(?:in|from|for)\s+(?:the\s+)?([a-z]+)\b", text):
        if word == "state" and state:
            continue
        if (
            word not in MONTHS
            and word.upper() != state
            and word not in qualifiers
            and word not in STATUSES
        ):
            return None

    groups = []
    if has(r"\b(?:by|per|each|across) (?:order )?status(?:es)?\b|\bstatus breakdown\b"):
        if (
            metric not in {"orders", "customers", "payments", "freight", "items", "products"}
            or status
        ):
            return None
        groups.append("status")
    if has(r"\bpayment (?:types?|methods?)\b"):
        if metric != "payments" or not has(r"\b(?:each|per|by|across|breakdown|break down)\b"):
            return None
        groups.append("payment_type")
    if has(
        r"monthly|per month|by (?:purchase )?month|each month|month.over.month|show month|return month|month by month|month wise"
    ):
        groups.append("month")
    if has(r"\b(?:states?|state code)\b") and not state:
        groups.append("seller_state" if "sellers" in metrics else "customer_state")
    if "categories" in metrics:
        if has(r"\b(?:category|categories)\s+(?:is|of|named|equals?|=)") or has(
            r"\b(?:product|category)\s*="
        ):
            return None
        groups.append("category")
    if metric == "reviews" and "late" in metrics:
        if not has(r"on.time|by delivery"):
            return None
        groups.append("delivery")
    if has(
        r"per seller|by seller\b|(?:top|which|bottom) (?:\w+ )?sellers|each seller|rank sellers"
    ) and not has("seller state"):
        groups.append("seller")
    if len(groups) > 1:
        return None
    group = groups[0] if groups else ""
    if group in {"seller", "seller_state", "category"} and metric not in {
        "orders",
        "gmv",
        "freight",
        "aov",
        "items",
        "products",
        "growth",
        "reviews",
        "duration",
        "late",
        "on_time",
        "cancellation",
    }:
        return None
    if min_orders and (
        group not in {"seller", "seller_state", "category", "customer_state"}
        or metric in {"growth", "reviews"}
    ):
        return None
    if metric == "growth":
        if len(years) == 2 and years[0] > years[1]:
            raise Unclear("Give the base year first, then the later year.")
        if len(years) == 2 and (set(years) != {2017, 2018} or months and max(months) > 7):
            raise Unclear("Use the same complete months between January and July in both years.")
        if group == "month" and len(years) == 1:
            if not months:
                months = tuple(range(1, 13))
        elif len(years) == 2 and group in {
            "",
            "category",
            "customer_state",
            "seller_state",
            "seller",
        }:
            if not months:
                months = tuple(range(1, 8))
            group = group or "year"
        else:
            raise Unclear("Choose monthly growth for one year or the same months in two years.")
    elif len(years) > 1:
        return None
    if metric in {"sellers", "repeat", "difference"} and group:
        return None
    rank = re.search(
        r"\b(?:top|bottom|which|highest|lowest)\s+(\d+|" + "|".join(NUMBERS) + r")\b", text
    )
    limit = 0
    if rank:
        limit = NUMBERS[rank[1]] if rank[1] in NUMBERS else int(rank[1])
        if not 1 <= limit <= 100 or not group or group == "month":
            raise Unclear("Request between one and 100 named groups.")
    if (
        group
        and not rank
        and has(r"\bwhich (?:customer |seller |product )?(?:state|category|seller)\b")
        and has(r"highest|lowest|most|fewest|largest|smallest|longest|shortest")
    ):
        limit = 1
    if "sellers" in metrics and metric != "sellers" and group not in {"seller", "seller_state"}:
        return None
    return Intent(
        metric,
        group,
        years,
        months,
        status,
        state,
        limit,
        has("lowest|fewest|bottom|shortest|cheapest|smallest first|ascending only|least revenue"),
        has("english"),
        threshold,
        has("per order|within each order|equally|order.weighted"),
        min_orders,
    )
