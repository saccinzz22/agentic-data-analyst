"""Typed data operations. No evaluator, generated programs, SQL or file paths."""

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal[
        "sum",
        "mean",
        "min",
        "max",
        "median",
        "std",
        "count",
        "missing",
        "correlation",
        "growth",
        "preview",
        "describe",
    ]
    metric: str | None = None
    group: str | None = None
    month: str | None = None
    filter_by: str | None = None
    equals: str | None = None
    limit: int = Field(default=20, ge=1, le=50)
    ascending: bool = False


class Clarify(ValueError):
    pass


def profile(frame):
    return [
        {
            "column": c,
            "type": str(frame[c].dtype),
            "missing": int(frame[c].isna().sum()),
            "distinct": int(frame[c].nunique()),
        }
        for c in frame
    ]


def rows(df):
    import json

    return json.loads(df.head(50).to_json(orient="records", double_precision=6))


def execute(df, p):
    op, m, g = p.operation, p.metric, p.group
    for key in (m, g, p.filter_by, p.month):
        if key is not None and key not in df:
            raise Clarify("Choose a column from the preview.")
    if p.filter_by:
        if not p.equals:
            raise Clarify("Give a filter value.")
        df = df[df[p.filter_by].astype(str).str.casefold() == p.equals.casefold()]
    if df.empty:
        raise Clarify("No rows match that filter. Check the spelling or change the value.")
    numbers = list(df.select_dtypes(include="number"))
    if op == "preview":
        return rows(df[[m]] if m else df)[: p.limit], "table"
    if op == "missing":
        return [{"column": c, "missing": int(df[c].isna().sum())} for c in df], "bar"
    if op == "describe":
        if m and m not in numbers:
            raise Clarify("Select a numeric column for statistics.")
        if not numbers:
            raise Clarify("There are no numeric columns.")
        return rows(
            df[[m] if m else numbers].describe().T.rename_axis("column").reset_index()
        ), "table"
    if op == "correlation":
        a = df[numbers].corr()
        out = [
            {"pair": f"{x} × {y}", "r": round(float(a.loc[x, y]), 6)}
            for i, x in enumerate(numbers)
            for y in numbers[i + 1 :]
            if np.isfinite(a.loc[x, y])
        ]
        if not out:
            raise Clarify(
                "Correlation requires two varying numeric columns with paired observations."
            )
        return sorted(out, key=lambda r: -abs(r["r"]))[: p.limit], "bar"
    if op != "count" and m not in numbers:
        raise Clarify("Specify one numeric measure, such as total revenue.")
    if m == g and g:
        raise Clarify("Choose different measure and grouping columns.")
    if p.month:
        if pd.api.types.is_numeric_dtype(df[p.month]):
            raise Clarify("Use an ISO date column.")
        dates = pd.to_datetime(df[p.month], errors="coerce", format="ISO8601")
        if dates.isna().any():
            raise Clarify("Monthly analysis needs valid YYYY-MM-DD dates.")
        month = dates.dt.strftime("%Y-%m").rename("month")
        if op == "growth":
            if not g or month.nunique() < 2:
                raise Clarify("Growth needs a category and at least two months.")
            if df[g].nunique() > 100:
                raise Clarify("Select a group with at most 100 categories.")
            values = df.groupby([g, month])[m].sum(min_count=1).unstack()
            if min(month) not in values or max(month) not in values:
                raise Clarify("Missing endpoint months.")
            result = (values[max(month)] - values[min(month)]).dropna()
        else:
            if g:
                raise Clarify("Ask for a month or a category breakdown separately.")
            result = aggregate(df, month, m, op)
    elif op == "growth":
        raise Clarify("Choose a date column for growth.")
    else:
        result = aggregate(df, g, m, op)
    name = op if op == "count" else f"{op} {m}"
    if isinstance(result, pd.Series):
        if not p.month or op == "growth":
            result = result.sort_values(ascending=p.ascending, kind="stable")
        result = result.dropna().iloc[: p.limit]
        if result.empty or not np.isfinite(result).all():
            raise Clarify("Insufficient valid data for this calculation.")
        return rows(
            result.rename(name).reset_index()
        ), "line" if p.month and op != "growth" else "bar"
    if not np.isfinite(result):
        raise Clarify("Insufficient valid data for this calculation.")
    return [{name: round(float(result), 6)}], "table"


def aggregate(df, g, m, op):
    if g is not None:
        series = df.groupby(g, dropna=False)
        if op == "count":
            return series.size()
        series = series[m]
    else:
        if op == "count":
            return len(df)
        series = df[m]
    return series.sum(min_count=1) if op == "sum" else getattr(series, op)()
