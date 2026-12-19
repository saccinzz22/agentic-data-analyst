"""Local Streamlit client. All database access goes through the HTTP API."""

import os
from uuid import uuid4

import httpx
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from analyst.analysis.calculations import Table
from analyst.analysis.charts import ChartSpec, render

BASE = "http://127.0.0.1:" + str(int(os.getenv("OLIST_API_PORT", "8765")))
TEAL = "#087D70"
INK = "#183449"
EXAMPLE = "Which five English product categories generated the most revenue in 2018?"
st.set_page_config(
    page_title="Olist · Commerce intelligence",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed",
)
st.html("""
<style>
[data-testid="stMainBlockContainer"]{max-width:1190px;padding:2.3rem 2.1rem 6rem}
[data-testid="stHeader"]{background:transparent;height:0}
[data-testid="stToolbar"]{display:none}
[data-testid="stMetricValue"]{font-size:clamp(22px,2.25vw,33px);font-weight:650;color:#17334a;letter-spacing:-.035em}
[data-testid="stMetricLabel"] p {color:#537080;font-size:.87rem}
[data-testid="stChatInput"]{border:1px solid #b7d2cd;border-radius:16px;box-shadow:0 5px 24px #1d4d5510}
[data-testid="stChatMessage"]{border-radius:14px}
h1,h2,h3{letter-spacing:-.036em}
h1{font-size:2rem!important}
h2{font-size:1.5rem!important}
header.olist{display:flex;align-items:center;justify-content:space-between;color:#203b50;padding-bottom:.35rem;gap:16px}
.brand{display:flex;align-items:center;gap:12px;font-weight:750;font-size:1.45rem;letter-spacing:-.04em}
.brand b{width:36px;height:36px;background:#087d70;display:inline-flex;gap:3px;align-items:flex-end;justify-content:center;padding:9px;border-radius:11px}
.brand i{width:4px;border-radius:3px;background:white;height:8px}
.brand i:nth-child(2){height:17px}.brand i:last-child{height:12px}
.brand span{border-left:1px solid #c2d3d6;padding-left:13px;color:#5c7181;font-weight:450;font-size:.94rem;letter-spacing:0}
.local{font-size:.8rem;color:#4a6474}.local:before{content:'●';color:#0d8d78;margin-right:6px}
.kicker{font-size:.72rem;letter-spacing:.13em;font-weight:700;color:#087d70;margin:6px 0 -8px}
hr{border-color:#dae5e8!important;margin:.22rem 0!important}
@media(max-width:650px){[data-testid="stMainBlockContainer"]{padding:1.35rem 1rem 5rem}.brand span{display:none}.local{font-size:.7rem}h1{font-size:1.65rem!important}}
</style>
<header class="olist"><div class="brand"><b><i></i><i></i><i></i></b>Olist<span>Commerce intelligence</span></div><div class="local">Local workspace</div></header>
""")


def request(path, body=None):
    try:
        response = httpx.request(
            "POST" if body is not None else "GET",
            BASE + path,
            json=body,
            timeout={"audit": 205, "gemini": 425}.get((body or {}).get("mode"), 22),
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 422:
            st.warning("Use a business question of 2–1,500 characters. SQL input is disabled.")
        else:
            st.error(
                "The API could not complete this request. Check the local service and database."
            )
    except httpx.HTTPError:
        st.error(f"Cannot reach the local analyst at {BASE}. Check the backend and try again.")
    return None


def heading(title, body):
    st.title(title)
    st.caption(body)


def plot(fig, key):
    st.plotly_chart(
        fig,
        key=key,
        width="stretch",
        theme=None,
        config={
            "displaylogo": False,
            "responsive": True,
            "modeBarButtonsToRemove": ["select2d", "lasso2d"],
        },
    )


def frame(grid):
    return pd.DataFrame(grid["rows"], columns=grid["columns"])


def result(r, key):
    sql_count = "SQL query" if r["queries"] == 1 else "SQL queries"
    hosted = r["model"] == "gemini-3.8-flash"
    if hosted and r["status"] == "verified" and not r["checks"]:
        st.caption("Gemini 3.8 Flash · SQL matched the independent calculation")
    if r["status"] == "checked":
        st.caption("Gemini 3.8 Flash · SQL and result checks only · No independent calculation")
    if r["status"] in ("verified", "checked"):
        st.write(r["answer"])
    elif r["status"] in ("refused", "unsupported", "unverified", "clarify", "empty"):
        st.info(r["answer"])
    else:
        st.warning(r["answer"])
    if r["chart"] and r["chart"]["kind"] != "table":
        spec = ChartSpec.model_validate(r["chart"])
        g = r["results"]
        fig = render(
            spec, Table(tuple(g["columns"]), tuple(tuple(row) for row in g["rows"]), (), "")
        )
        fig.update_layout(
            height=max(325, min(880, fig.layout.height - 80)),
            margin_t=80,
            margin_b=42,
            title_font_size=17,
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
        )
        if spec.horizontal:
            if spec.format == "BRL":
                fig.update_xaxes(tickformat=",.0f", nticks=7)
            labels = list(dict.fromkeys(str(v[0]) for v in g["rows"]))
            fig.update_yaxes(
                tickvals=labels, ticktext=[v.replace("_", " ").title() for v in labels]
            )
        plot(fig, key)
    if r["insights"]:
        for item in r["insights"]:
            st.caption(item)
    if r["results"]:
        with st.expander(
            "Results and numerical evidence",
            expanded=bool(r["chart"] and r["chart"]["kind"] == "table"),
        ):
            st.dataframe(frame(r["results"]), hide_index=True, width="stretch")
            for e in r["evidence"]:
                st.caption("Calculation · " + e["formula"])
                st.dataframe(frame(e["components"]), hide_index=True, width="stretch")
                st.caption("Each result row points to these input rows, starting at zero.")
                st.json(e["sources"], expanded=False)
        with st.expander("Executed SQL and sources"):
            st.caption(" · ".join(r["source_tables"]))
            for index, sql in enumerate(r["sql"]):
                if hosted:
                    is_draft = index < r["trace"].count("executed")
                    st.caption("Gemini SQL draft" if is_draft else "Independent evidence query")
                st.code(sql, language="sql")
            for item in r["assumptions"]:
                st.write(item)
    for item in r["limitations"]:
        if hosted and item.startswith(("Gemini", "Google")):
            st.warning(item)
        else:
            st.caption(item)
    with st.expander("Execution trace"):
        st.write(" → ".join(t.replace("_", " ").capitalize() for t in r["trace"]))
        if r["checks"]:
            st.write("Draft diagnostics · " + ", ".join(r["checks"]))
        st.caption(
            f"{r['model']} · {r['queries']} queries · {r['sql_ms']:.1f} ms SQL · {r['retries']} retries"
        )
        st.json(r["usage"])
        st.caption("Request " + r["request_id"])
    st.caption(
        f"{r['status'].capitalize()}  ·  {r['latency_ms']:,.0f} ms  ·  {r['usage']['input_tokens'] + r['usage']['output_tokens']:,} tokens  ·  {r['queries']} {sql_count}"
    )


def chat():
    if "sid" not in st.session_state:
        st.session_state.sid = uuid4().hex
        st.session_state.turns = []
        st.session_state.demo = True
    left, right = st.columns([4, 1], vertical_alignment="center")
    with left:
        heading(
            "AI Data Analyst",
            "Ask about Olist orders, customers and deliveries. Purchases span September 2016 to October 2018.",
        )
    with right:
        if st.button("New session", icon=":material/refresh:", width="stretch"):
            if request("/session/reset", {"session_id": st.session_state.sid}):
                st.session_state.sid = uuid4().hex
                st.session_state.turns = []
                st.session_state.demo = False
                st.rerun()
    providers = request("/providers")
    if not providers:
        return
    ready = providers["gemini"] == "configured"
    modes = {
        "Gemini 3.8 Flash": "gemini",
        "Local calculations": "verified",
        "Local Ollama audit": "audit",
    }
    label = st.radio("Analysis mode", list(modes), horizontal=True, index=0 if ready else 1)
    mode = modes[label]
    hosted = mode == "gemini"
    if hosted:
        if not ready:
            st.warning(
                "Set GEMINI_API_KEY in .env, keep BENCHMARK_MAX_USD at 0 and restart the API."
            )
            return
        st.caption(
            "Google receives your question, relevant schema and metric definitions. "
            "One correction may send the previous query and diagnostic labels. Use public data only. Query results stay local. Local and Gemini chats are separate."
        )
    with st.expander("Chart settings and available tables"):
        pref = st.selectbox(
            "Chart preference",
            ["Auto", "Bar", "Line", "Table", "Histogram", "Donut", "Scatter", "None"],
        )
        if st.checkbox("Show available tables"):
            schema = request("/schema")
            if schema:
                st.table(pd.DataFrame(schema["tables"].items(), columns=["Table", "Row meaning"]))
    options = {
        "Revenue trend": "Monthly item revenue in 2017",
        "Customer cities": "Top 5 customer cities by delivered revenue in 2017",
        "Repeat customers": "What is the repeat customer rate?",
        "Late deliveries": "What is the late delivery rate?",
    }
    selected = None
    for col, (name, q) in zip(st.columns(4), options.items(), strict=True):
        if col.button(name, help=q, width="stretch"):
            selected = q
    prompt = st.container().chat_input(
        "Ask a business question or follow up with a different year…", max_chars=1500
    )
    q = prompt or selected
    demo = st.session_state.demo and not q and not hosted
    if demo:
        q = EXAMPLE
    if q:
        body = dict(
            session_id=st.session_state.sid,
            question=q,
            chart_preference=pref.lower() if not demo else "auto",
            mode="verified" if demo else mode,
        )
        with st.spinner("Checking the evidence…"):
            response = request("/analyse", body)
        if response:
            if not hosted:
                st.session_state.demo = False
            st.session_state.turns = ([*st.session_state.turns, (q, response, demo, hosted)])[-6:]
    turns = [t for t in st.session_state.turns if t[3] == hosted]
    if not turns:
        st.info("Choose a suggested question or type your own in the question box.")
    for question, response, is_example, _ in reversed(turns):
        if is_example:
            st.html('<div class="kicker">LIVE EXAMPLE</div>')
            st.subheader(question)
        else:
            with st.chat_message("user"):
                st.text(question)
        with st.container(border=True):
            result(response, response["request_id"])
        if is_example:
            st.caption("Try “What about 2017?” followed by “Show the comparison as a bar chart.”")


def overview():
    heading(
        "Business Overview",
        "Brazil · September 2016 to October 2018 · BRL · First and last years are partial",
    )
    data = request("/overview")
    if not data:
        return
    m = data["metrics"]
    for col, (label, value) in zip(
        st.columns(4),
        [
            ("Orders", f"{m['orders']:,}"),
            ("Unique customers", f"{m['people']:,}"),
            ("Delivered item revenue", f"R$ {m['revenue'] / 1e6:.2f}M"),
            ("Average order value", f"R$ {m['aov']:.2f}"),
        ],
        strict=True,
    ):
        col.metric(label, value, border=True)
    left, right = st.columns([1.25, 1])
    with left, st.container(border=True):
        st.subheader("Monthly item revenue")
        st.caption("2017 · The only complete purchase year")
        monthly = frame(data["monthly"])
        fig = go.Figure(
            go.Scatter(
                x=monthly.month,
                y=monthly.gmv,
                mode="lines+markers",
                line=dict(width=3, color=TEAL),
                marker_size=6,
                fill="tozeroy",
                fillcolor="rgba(8,125,112,0.09)",
                hovertemplate="%{x}<br>R$ %{y:,.2f}<extra></extra>",
            )
        )
        fig.update_layout(
            template="plotly_white",
            height=320,
            margin=dict(l=0, r=12, t=14, b=10),
            font_color=INK,
            xaxis_tickformat="%b",
            yaxis_tickprefix="R$ ",
            yaxis_rangemode="tozero",
        )
        plot(fig, "trend")
    with right, st.container(border=True):
        st.subheader("Leading categories")
        st.caption("Delivered item revenue · Full snapshot")
        cats = frame(data["categories"]).sort_values("gmv")
        fig = go.Figure(
            go.Bar(
                y=cats.category.str.replace("_", " ").str.title(),
                x=cats.gmv,
                orientation="h",
                marker_color=[TEAL if k == len(cats) - 1 else "#6694AD" for k in range(len(cats))],
                hovertemplate="%{y}<br>R$ %{x:,.2f}<extra></extra>",
            )
        )
        fig.update_layout(
            template="plotly_white",
            height=320,
            margin=dict(l=0, r=12, t=14, b=10),
            font_color=INK,
            xaxis_tickprefix="R$ ",
            bargap=0.32,
        )
        plot(fig, "category")
    st.subheader("Delivery performance")
    a, b, c = st.columns(3)
    a.metric("On time", f"{m['on_time']:.2f}%")
    b.metric("Late", f"{m['late']:.2f}%")
    c.metric("Mean delivery time", f"{m['duration']:.2f} days")
    st.caption(
        "Delivery rates use calendar dates with both dates known. Item revenue excludes freight. Customers are counted by their unique person identifier."
    )
    with st.expander("Data and SQL"):
        st.write(f"Full delivered item revenue · R$ {m['revenue']:,.2f}")
        st.dataframe(monthly, hide_index=True)
        st.dataframe(cats, hide_index=True)
        for sql in data["sql"]:
            st.code(sql, language="sql")


def evaluation():
    heading(
        "Agent Evaluation", "Saved local measurements · 15 December 2026 · Custom Olist questions"
    )
    data = request("/evaluation")
    if not data:
        return
    current, h = data["current"], data["historical"]
    new = current["enhanced"]
    m = new["summary"]
    prev = current["original"]["summary"]
    st.subheader("New holdout · verified answers")
    a, b, c, d = st.columns(4)
    a.metric(
        "Overall accuracy",
        f"{m['accuracy']:.2f}%",
        f"{m['accuracy'] - prev['accuracy']:.2f} pp",
        border=True,
    )
    b.metric("Correct", f"{m['correct']} / {m['questions']}", border=True)
    c.metric("Withheld", str(m["withheld"]), border=True)
    d.metric("Median time", f"{new['latency_ms']['median']:.0f} ms", border=True)
    st.caption(
        f"The original matched {prev['correct']}/{m['questions']} on the same questions. The enhanced version issued {m['wrong']} wrong answers. Withheld answers count as misses. The 95% Wilson interval is {m['interval'][0]}% to {m['interval'][1]}%. The goal is 85%."
    )
    levels = ["easy", "intermediate", "advanced"]
    fig = go.Figure()
    for name, key, color in [("Original", "original", "#9EB6C7"), ("Enhanced", "enhanced", TEAL)]:
        vals = [current[key]["difficulty"][level] for level in levels]
        fig.add_bar(
            name=name,
            x=[level.title() for level in levels],
            y=[v["accuracy"] for v in vals],
            text=[f"{v['correct']}/{v['questions']}" for v in vals],
            marker_color=color,
        )
    fig.update_layout(
        template="plotly_white",
        height=310,
        margin=dict(l=10, r=10, b=0, t=5),
        yaxis=dict(range=[0, 105], ticksuffix="%"),
        bargap=0.42,
        legend=dict(orientation="h", y=-0.18),
    )
    plot(fig, "tiers")
    st.subheader("Earlier paired SQL experiment")
    st.caption(
        "Separate 12-question sample from Phase 4. The verified modes score calculated tables. The two SQL baselines score generated queries."
    )
    pdrows = []
    for key, label in [
        ("direct", "Direct SQL"),
        ("schema", "Schema-aware SQL"),
        ("audit", "Agent with verification"),
        ("verified", "Verified only"),
    ]:
        v = h["paired"][key]
        pdrows.append(
            {
                "System": label,
                "Matches": f"{v['correct']}/{v['n']}",
                "Accuracy": f"{v['accuracy_pct']:.2f}%",
                "Draft SQL ran": f"{h['paired']['schema' if key == 'audit' else key]['executed']}/{v['n']}"
                if key != "verified"
                else "—",
                "Median": f"{v['latency_ms']['median'] / 1000:.3f}s",
                "Tokens": v["usage"]["input_tokens"] + v["usage"]["output_tokens"],
                "API cost": f"${v['usage']['estimated_usd']:.2f}",
            }
        )
    st.dataframe(pdrows, hide_index=True, width="stretch")
    st.caption(
        "Audit reuses the schema-aware draft. SQL timings combine recorded generation with replay. The new holdout ran without model calls."
    )
    with st.expander("Earlier controls and safety", expanded=True):
        a = h["ablation"]
        st.write(
            f"Corrections recovered execution for {a['recovered_execution']}/{a['eligible']} recoverable failures. They recovered correct results for {a['recovered_correct']}/{a['eligible']}."
        )
        st.write(
            f"Phase 4 safety · {h['safety']['passed']}/{h['safety']['n']} passed. Conversations · {h['conversations']['passed']}/{h['conversations']['n']} passed."
        )
    with st.expander("Examples of matches, errors and abstentions"):
        for example in data["examples"]:
            st.markdown("**" + example["question"] + "**")
            tag = (
                "Match"
                if example["correct"]
                else "Wrong result"
                if example["status"] == "verified"
                else "Withheld"
            )
            st.caption(example["version"].title() + " · " + tag)
            st.write(example["message"])


page = st.segmented_control(
    "Workspace",
    ["AI Data Analyst", "Business Overview", "Agent Evaluation"],
    default="AI Data Analyst",
    required=True,
    label_visibility="collapsed",
    width="stretch",
)
st.divider()
{"AI Data Analyst": chat, "Business Overview": overview, "Agent Evaluation": evaluation}[page]()
