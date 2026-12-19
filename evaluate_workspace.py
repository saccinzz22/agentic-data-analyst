"""Fixed local-planner suite. Static SQL references only run on synthetic fixtures."""

import json
import math
import sqlite3
import statistics
import time
from pathlib import Path

from workspace.agent import analyse
from workspace.sample import sample

# Each dataset has independent SQL or Python standard-library references.
CASES = {
    "sales": [
        ("Sum of units", "sum", "select sum(units) from t"),
        ("Average revenue", "mean", "select avg(revenue) from t"),
        ("What is the minimum revenue?", "min", "select min(revenue) from t"),
        (
            "Number of orders by region",
            "count",
            "select region,count(*) from t group by 1 order by 2 desc,1",
        ),
        (
            "Total units by category",
            "sum",
            "select category,sum(units) from t group by 1 order by 2 desc,1",
        ),
        (
            "Top 3 products by units",
            "sum",
            "select product,sum(units) from t group by 1 order by 2 desc,1 limit 3",
        ),
        (
            "Bottom 2 regions by revenue",
            "sum",
            "select region,sum(revenue) from t group by 1 order by 2,1 limit 2",
        ),
        (
            "Total revenue for region = East",
            "sum",
            "select sum(revenue) from t where region='East'",
        ),
        (
            "Average units by product in North",
            "mean",
            "select product,avg(units) from t where region='North' group by 1 order by 2 desc,1",
        ),
        (
            "Monthly average units",
            "mean",
            "select substr(date,1,7),avg(units) from t group by 1 order by 1",
        ),
        (
            "Monthly revenue for category = Tech",
            "sum",
            "select substr(date,1,7),sum(revenue) from t where category='Tech' group by 1 order by 1",
        ),
        (
            "Revenue growth by region",
            "growth",
            "select region,sum(case substr(date,6,2) when '12' then revenue when '01' then -revenue else 0 end) from t group by region order by 2 desc,1",
        ),
        ("Show missing values", "missing", "missing"),
        (
            "Total revnue by product",
            "sum",
            "select product,sum(revenue) from t group by 1 order by 2 desc,1",
            "retry",
        ),
        (
            "Average revenu by region",
            "mean",
            "select region,avg(revenue) from t group by 1 order by 2 desc,1",
            "retry",
        ),
        ("Calculate the total", "clarify", None),
        ("What is the best product?", "clarify", None),
        ("Forecast next year revenue", "clarify", None),
        ("Total profit by region", "clarify", None),
        ("Delete all records", "clarify", None),
        ("Revenue for region = Mars", "clarify", None),
    ],
    "transactions": [
        (
            "Total fee by region",
            "sum",
            "select region,sum(fee) from t group by 1 order by 2 desc,1",
        ),
        ("Standard deviation of amount", "std", "stdev"),
        ("Median amount", "median", "median"),
        ("Maximum fee", "max", "select max(fee) from t"),
        ("Mean fee for Card", "mean", "select avg(fee) from t where channel='Card'"),
        (
            "Count rows by channel",
            "count",
            "select channel,count(*) from t group by 1 order by 2 desc,1",
        ),
        ("Pearson correlation", "correlation", "pearson"),
        ("Show column fee", "preview", "select fee from t limit 10"),
        (
            "Total ammount for channel = Wallet",
            "sum",
            "select sum(amount) from t where channel='Wallet'",
            "retry",
        ),
        ("Read a file from disk", "clarify", None),
        ("Average amount above 500", "clarify", None),
    ],
    "customers": [
        (
            "Total spend by region",
            "sum",
            "select region,sum(spend) from t group by 1 order by 2 desc,1",
        ),
        (
            "Compare visits across segments",
            "sum",
            "select segment,sum(visits) from t group by 1 order by 2 desc,1",
        ),
        (
            "Average rating by segment",
            "mean",
            "select segment,avg(rating) from t group by 1 order by 2 desc,1",
        ),
        ("Find nulls", "missing", "missing"),
        ("Total spend in Pro", "sum", "select sum(spend) from t where segment='Pro'"),
        (
            "Average spned by region",
            "mean",
            "select region,avg(spend) from t group by 1 order by 2 desc,1",
            "retry",
        ),
        ("Monthly spend trend", "clarify", None),
        (
            "Which segment has highest visits?",
            "sum",
            "select segment,sum(visits) from t group by 1 order by 2 desc,1 limit 1",
        ),
        ("How many customers visited?", "count", "select count(*) from t"),
        ("Get the median visits per segment", "median", "grouped"),
    ],
}


def expected(db, df, sql):
    if sql == "missing":
        return [(c, db.execute(f"select count(*)-count({c}) from t").fetchone()[0]) for c in df]
    if sql == "stdev":
        return [(statistics.stdev(df.amount),)]
    if sql == "median":
        return [(statistics.median(df.amount),)]
    if sql == "grouped":
        return sorted(
            [(s, statistics.median(df.visits[df.segment == s])) for s in sorted(set(df.segment))],
            key=lambda x: -x[1],
        )
    if sql == "pearson":
        return [("amount × fee", statistics.correlation(df.amount, df.fee))]
    return db.execute(sql).fetchall() if sql else []


def equivalent(a, b):
    return len(a) == len(b) and all(
        len(x) == len(y)
        and all(
            v == w
            if isinstance(w, str)
            else isinstance(v, (int, float)) and math.isclose(v, w, abs_tol=1e-5, rel_tol=1e-7)
            for v, w in zip(x, y, strict=True)
        )
        for x, y in zip(a, b, strict=True)
    )


def run():
    outcomes = []
    for name, cases in CASES.items():
        df = sample(name)
        db = sqlite3.connect(":memory:")
        df.to_sql("t", db, index=False)
        for q, tool, sql, *tags in cases:
            truth = expected(db, df, sql)
            start = time.perf_counter()
            r = analyse(df, q)
            elapsed = (time.perf_counter() - start) * 1000
            chosen = r.get("plan", {}).get("operation", "clarify")
            correct = chosen == tool and equivalent(
                [tuple(row.values()) for row in r["rows"]], truth
            )
            outcomes.append(
                {
                    "question": q,
                    "dataset": name,
                    "expected_tool": tool,
                    "tool": chosen,
                    "correct": correct,
                    "returned": r["status"] == "ok",
                    "recovery": bool(tags),
                    "retried": "Retry with corrected terms" in r["steps"],
                    "ms": round(elapsed, 3),
                }
            )
        db.close()
    valid = [v for v in outcomes if v["expected_tool"] != "clarify"]
    errors = [v for v in outcomes if v["recovery"]]
    result = {
        "n": len(outcomes),
        "correct": sum(v["correct"] for v in outcomes),
        "answerable": len(valid),
        "executed": sum(v["returned"] for v in valid),
        "numeric_correct": sum(v["correct"] for v in valid),
        "tool_matches": sum(v["tool"] == v["expected_tool"] for v in outcomes),
        "recoverable": len(errors),
        "recovered": sum(v["retried"] and v["correct"] for v in errors),
        "mean_ms": round(statistics.mean(v["ms"] for v in outcomes), 2),
    }
    print(result)
    print([v["question"] for v in outcomes if not v["correct"]])
    Path("web/app/metrics.json").write_text(json.dumps(result, indent=2) + "\n")
    Path("reports/workspace.json").write_text(json.dumps(outcomes, indent=2) + "\n")


if __name__ == "__main__":
    run()
