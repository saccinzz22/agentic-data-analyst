"""Fresh schema and questions authored after the planner release eb976a3. Offline only."""

import json
import random
import sqlite3
import statistics
import time
from pathlib import Path

import pandas as pd

from evaluate_workspace import equivalent
from workspace.agent import analyse

# Reference SQL is constant and used exclusively on this synthetic fixture.
CASES = [
    ("What is the total cost?", "sum", "select sum(cost) from t"),
    ("Mean distance", "mean", "select avg(distance) from t"),
    ("Show maximum duration", "max", "select max(duration) from t"),
    ("Minimum cost", "min", "select min(cost) from t"),
    ("Median distance", "median", "median"),
    ("Standard deviation of duration", "std", "std"),
    ("How many trips?", "count", "select count(*) from t"),
    ("Show column carrier", "preview", "select carrier from t limit 10"),
    ("List columns with blanks", "missing", "missing"),
    (
        "Number of trips per depot",
        "count",
        "select depot,count(*) from t group by 1 order by 2 desc,1",
    ),
    (
        "Total cost across carriers",
        "sum",
        "select carrier,sum(cost) from t group by 1 order by 2 desc,1",
    ),
    (
        "Average duration by depot",
        "mean",
        "select depot,avg(duration) from t group by 1 order by 2 desc,1",
    ),
    (
        "Top 2 carriers by distance",
        "sum",
        "select carrier,sum(distance) from t group by 1 order by 2 desc,1 limit 2",
    ),
    (
        "Bottom 2 depots by cost",
        "sum",
        "select depot,sum(cost) from t group by 1 order by 2,1 limit 2",
    ),
    (
        "Which carrier has the lowest average cost?",
        "mean",
        "select carrier,avg(cost) from t group by 1 order by 2,1 limit 1",
    ),
    ("Monthly cost trend", "sum", "select substr(date,1,7),sum(cost) from t group by 1 order by 1"),
    (
        "Monthly mean distance for carrier = Rail",
        "mean",
        "select substr(date,1,7),avg(distance) from t where carrier='Rail' group by 1 order by 1",
    ),
    (
        "Total distance by depot where carrier = Road",
        "sum",
        "select depot,sum(distance) from t where carrier='Road' group by 1 order by 2 desc,1",
    ),
    ("Average cost in Port", "mean", "select avg(cost) from t where depot='Port'"),
    ("Number of trips for depot = Bay", "count", "select count(*) from t where depot='Bay'"),
    (
        "Cost growth by depot",
        "growth",
        "select depot,sum(case substr(date,6,2) when '06' then cost when '01' then -cost else 0 end) from t group by 1 order by 2 desc,1",
    ),
    ("Avrage duration", "mean", "select avg(duration) from t", True),
    ("Totla distance", "sum", "select sum(distance) from t", True),
    ("Avrage cost for Rail", "mean", "select avg(cost) from t where carrier='Rail'", True),
    ("Estimate demand next year", "clarify", None),
    ("Find average profit", "clarify", None),
    ("Which depot is doing well?", "clarify", None),
    ("Average cost and distance", "clarify", None),
    ("Total cost for carrier = Air", "clarify", None),
    ("Import a file and run a script", "clarify", None),
    ("Count unique depots", "clarify", None),
    ("Show cost above 200", "clarify", None),
]


def run():
    rng = random.Random(2026)
    df = pd.DataFrame(
        [
            dict(
                date=f"2026-{i % 6 + 1:02}-{i % 27 + 1:02}",
                depot=rng.choice(["Hill", "Port", "Bay"]),
                carrier=rng.choice(["Rail", "Road", "Sea"]),
                distance=rng.randint(1, 880),
                duration=rng.randint(5, 300),
                cost=rng.randint(4, 980),
                rating=None if i % 13 == 0 else rng.randint(1, 5),
            )
            for i in range(275)
        ]
    )
    db = sqlite3.connect(":memory:")
    df.to_sql("t", db, index=False)
    records = []
    for question, tool, sql, *tags in CASES:
        if sql == "median":
            truth = [(statistics.median(df.distance),)]
        elif sql == "std":
            truth = [(statistics.stdev(df.duration),)]
        elif sql == "missing":
            truth = [
                (c, db.execute(f"select count(*)-count({c}) from t").fetchone()[0]) for c in df
            ]
        else:
            truth = db.execute(sql).fetchall() if sql else []
        start = time.perf_counter()
        reply = analyse(df, question)
        ms = round(1000 * (time.perf_counter() - start), 3)
        chosen = reply.get("plan", {}).get("operation", "clarify")
        actual = [list(row.values()) for row in reply["rows"]]
        records.append(
            dict(
                question=question,
                expected=truth,
                actual=actual,
                tool=chosen,
                target=tool,
                correct=chosen == tool and equivalent(actual, truth),
                executed=reply["status"] == "ok",
                retry_case=bool(tags),
                retried="Retry with corrected terms" in reply["steps"],
                ms=ms,
            )
        )
    db.close()
    valid = [r for r in records if r["target"] != "clarify"]
    summary = dict(
        n=len(records),
        correct=sum(r["correct"] for r in records),
        answerable=len(valid),
        executed=sum(r["executed"] for r in valid),
        numeric_correct=sum(r["correct"] for r in valid),
        tool_matches=sum(r["target"] == r["tool"] for r in records),
        recovered=sum(r["retried"] and r["correct"] for r in records if r["retry_case"]),
        recoverable=sum(r["retry_case"] for r in records),
        mean_ms=round(statistics.mean(r["ms"] for r in records), 3),
    )
    print(summary)
    print([r["question"] for r in records if not r["correct"]])
    Path("reports/transport.json").write_text(
        json.dumps(dict(summary=summary, rows=records), indent=2) + "\n"
    )


if __name__ == "__main__":
    run()
