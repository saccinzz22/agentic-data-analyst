"""Seeded synthetic examples. No source customers or transactions."""

import random
from datetime import date, timedelta

import pandas as pd

SAMPLES = {
    "sales": [
        "Which product generated the highest revenue?",
        "Show monthly sales trends",
        "Which region has the highest average order value?",
        "Compare total revenue across categories",
        "Which category experienced the largest growth?",
        "Show the top five customers by total spending",
    ],
    "transactions": [
        "Total amount by channel",
        "Average amount by region",
        "Monthly amount trend",
        "Median fee",
        "Strongest numerical correlations",
    ],
    "customers": [
        "Average spend by segment",
        "Total visits by region",
        "Identify columns with missing values",
        "Top five customers by spend",
        "Strongest numerical correlations",
    ],
}


def sample(name):
    rng = random.Random(42)
    rows = []
    for i in range(360):
        region = rng.choice(["East", "West", "North", "South"])
        dt = (date(2025, 1, 1) + timedelta(days=i)).isoformat()
        if name == "sales":
            p = rng.randrange(6)
            qty = rng.randrange(1, 9)
            rows.append(
                dict(
                    date=dt,
                    product=["Notebook", "Pencil", "Lamp", "Desk", "Camera", "Speaker"][p],
                    category=["Stationery", "Home", "Tech"][p // 2],
                    region=region,
                    customer=f"C{rng.randrange(1, 46):02}",
                    units=qty,
                    revenue=qty * [12, 3, 47, 159, 320, 85][p],
                    discount=None if i % 15 == 0 else rng.randrange(5),
                )
            )
        elif name == "transactions":
            amount = rng.randrange(20, 1200)
            rows.append(
                dict(
                    date=dt,
                    region=region,
                    channel=rng.choice(["Card", "Transfer", "Wallet"]),
                    amount=amount,
                    fee=round(amount * 0.012 + rng.random(), 2),
                )
            )
        else:
            visits = rng.randrange(2, 31)
            rows.append(
                dict(
                    customer=f"C{i + 1:03}",
                    region=region,
                    segment=rng.choice(["Basic", "Plus", "Pro"]),
                    visits=visits,
                    spend=visits * rng.randrange(10, 25),
                    rating=None if i % 11 == 0 else rng.randrange(1, 6),
                )
            )
    return pd.DataFrame(rows)
