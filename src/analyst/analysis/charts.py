"""Validated Plotly specs. No arbitrary model-provided chart code."""

from html import escape
from typing import Literal

import pandas as pd
import plotly.graph_objects as go
from pydantic import BaseModel, ConfigDict, Field

from analyst.analysis.calculations import Table, numeric
from analyst.analysis.intent import Intent


class ChartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["bar", "line", "scatter", "histogram", "donut", "table"]
    title: str = Field(min_length=1, max_length=140)
    subtitle: str = Field(default="", max_length=240)
    x: str
    y: str | None = None
    group: str | None = None
    x_label: str = ""
    y_label: str = ""
    sort: Literal["input", "x", "descending"] = "input"
    format: Literal["BRL", "%", "days", "count", "score", "number"] = "number"
    horizontal: bool = False


def choose_chart(intent: Intent, table: Table, preference: str | None = None) -> ChartSpec | None:
    if not table.rows or len(table.columns) < 2 or preference == "none":
        return None
    kind = preference or ("line" if intent.group == "month" else "bar")
    if len(table.rows) == 1 and not preference:
        return None
    if kind == "donut" and (
        intent.limit
        or intent.min_orders
        or intent.metric not in {"gmv", "freight", "payments", "orders"}
        or intent.metric == "orders"
        and intent.group in {"category", "seller", "seller_state"}
    ):
        raise ValueError("A share chart requires a complete additive breakdown.")
    x, y = table.columns[:2]
    if kind == "histogram":
        x, y = y, None
    subtitle = []
    if intent.years:
        subtitle.append("Purchase year " + ", ".join(map(str, intent.years)))
    if intent.state:
        subtitle.append("Customer state " + intent.state)
    if intent.limit:
        subtitle.append(("Bottom " if intent.ascending else "Top ") + str(intent.limit))
    return ChartSpec(
        kind=kind,
        title=intent.label + " by " + intent.group.replace("_", " "),
        subtitle=" · ".join(subtitle),
        x=x,
        y=y,
        x_label=x.replace("_", " ").title(),
        y_label=intent.label,
        sort="x" if kind == "line" else "input",
        format=intent.unit,
        horizontal=kind == "bar" and intent.group != "month",
    )


def render(spec: ChartSpec, table: Table) -> go.Figure:
    if not table.rows or len(set(table.columns)) != len(table.columns):
        raise ValueError("Chart requires observations and distinct columns.")
    if any(c is not None and c not in table.columns for c in (spec.x, spec.y, spec.group)):
        raise ValueError("Chart refers to an unknown column.")
    if len(table.rows) > 500:
        raise ValueError("Chart exceeds the result budget.")
    frame = pd.DataFrame(table.rows, columns=table.columns)
    if spec.group and spec.group in (spec.x, spec.y):
        raise ValueError("A grouping column must be distinct from the axes.")
    if spec.horizontal and spec.kind != "bar":
        raise ValueError("Horizontal orientation is supported for bars only.")
    heading = dict(
        text=escape(spec.title),
        x=0.03,
        xanchor="left",
        subtitle=dict(text=escape(spec.subtitle), font=dict(size=13, color="#506775")),
    )
    if spec.kind == "table":
        return go.Figure(
            go.Table(
                header=dict(values=[escape(c) for c in table.columns]),
                cells=dict(values=[[escape(str(v)) for v in frame[c]] for c in table.columns]),
            ),
            layout=dict(title=heading),
        )
    if spec.kind != "histogram" and (not spec.y or spec.y == spec.x):
        raise ValueError("Two distinct axes are required.")
    if spec.kind == "histogram" and spec.y:
        raise ValueError("Histograms take one numeric axis.")
    if frame[spec.x].isna().any() or (spec.group and frame[spec.group].isna().any()):
        raise ValueError("Chart labels and groups must be present.")
    if spec.kind in {"scatter", "histogram"}:
        frame[spec.x] = [float(numeric(v)) for v in frame[spec.x]]
    if spec.y:
        frame[spec.y] = [float(numeric(v)) for v in frame[spec.y]]
    if spec.sort == "x":
        frame = frame.sort_values(spec.x, kind="stable")
    elif spec.sort == "descending" and spec.y:
        frame = frame.sort_values(spec.y, ascending=False, kind="stable")
    if (
        spec.kind in ("bar", "line", "donut")
        and frame.duplicated([spec.x] + ([spec.group] if spec.group else [])).any()
    ):
        raise ValueError("Chart grouping contains duplicate categories.")
    if spec.kind == "donut" and (
        spec.group
        or len(frame) > 6
        or len(frame) < 2
        or (frame[spec.y] < 0).any()
        or frame[spec.y].sum() <= 0
    ):
        raise ValueError("Use two to six nonnegative parts with a positive total.")
    fig = go.Figure()
    groups = frame.groupby(spec.group, sort=False) if spec.group else [("", frame)]
    for name, data in groups:
        if spec.kind == "line":
            labels = data[spec.x]
            if labels.map(lambda v: isinstance(v, str)).any():
                dates = labels.astype(str)
                if dates.str.fullmatch(r"\d{4}-(0[1-9]|1[0-2])").all():
                    periods = pd.PeriodIndex(dates, freq="M")
                    if any(
                        b.ordinal - a.ordinal != 1
                        for a, b in zip(periods[:-1], periods[1:], strict=True)
                    ):
                        raise ValueError("The time series contains gaps. Use bars or a table.")
                else:
                    pd.to_datetime(dates, format="%Y-%m-%d", errors="raise")
            else:
                for value in labels:
                    numeric(value)
            if not labels.is_monotonic_increasing:
                raise ValueError("A line chart needs increasing dates or numbers.")
        x = [escape(v) if isinstance(v, str) else v for v in data[spec.x]]
        y = data[spec.y].tolist() if spec.y else None
        label = escape(str(name))
        if spec.kind == "bar":
            fig.add_bar(
                name=label,
                x=y if spec.horizontal else x,
                y=x if spec.horizontal else y,
                orientation="h" if spec.horizontal else "v",
            )
        elif spec.kind in ("line", "scatter"):
            fig.add_scatter(
                name=label, x=x, y=y, mode="lines+markers" if spec.kind == "line" else "markers"
            )
        elif spec.kind == "histogram":
            fig.add_histogram(name=label, x=x)
        else:
            fig.add_pie(name=label, labels=x, values=y, hole=0.55, sort=False)
    fig.update_layout(
        template="plotly_white",
        title=heading,
        showlegend=bool(spec.group) or spec.kind == "donut",
        colorway=["#146B70", "#DD7741", "#5157A6", "#D8A431", "#578552", "#8B516A"],
        font=dict(family="Arial, sans-serif", color="#142D39"),
        barmode="group",
        height=max(460, 160 + frame[spec.x].nunique() * (57 if spec.group else 32))
        if spec.horizontal
        else 460,
        margin=dict(l=45, r=55, t=100, b=65),
        bargroupgap=0.08,
        bargap=0.27,
    )
    if spec.kind != "donut":
        labels = [escape(spec.x_label or spec.x), escape(spec.y_label or spec.y or "Count")]
        if spec.kind == "histogram":
            labels = [labels[0], "Frequency"]
        if spec.horizontal:
            labels.reverse()
            fig.update_yaxes(autorange="reversed")
        fig.update_xaxes(title=labels[0], automargin=True)
        fig.update_yaxes(title=labels[1], automargin=True)
        axis = fig.update_xaxes if spec.horizontal or spec.kind == "histogram" else fig.update_yaxes
        axis(
            tickprefix="R$ " if spec.format == "BRL" else "",
            ticksuffix="%" if spec.format == "%" else "",
            tickformat=",.0f" if spec.format == "count" else ",.2f",
        )
    return fig
