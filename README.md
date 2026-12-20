# Pivot · Agentic data analyst

**[Live app](https://agentic-data-analyst-s22.vercel.app)** · [Render mirror](https://agentic-data-analyst-s22.onrender.com) · [API reference](https://agentic-data-analyst-s22.onrender.com/docs) · [Health](https://agentic-data-analyst-s22.onrender.com/health)

The Vercel dashboard loads independently. The first calculation or search after inactivity can take 60–90 seconds while the free Render API wakes up.

A question like “Which product generated the highest revenue?” requires choosing the measure, grouping the rows, sorting the totals and checking the result. Pivot turns that question into a typed plan and runs it against a small CSV. Try **Online sales**, **Compare total revenue across categories**, then **Now by region**. Inspect Analysis steps, switch between chart and table, export JSON or reset the session.

![Sales categories and their computed revenue](docs/dashboard.png)

## How it works

```mermaid
flowchart LR
  UI[Next.js and Recharts] --> API[FastAPI]
  API --> S[In-memory session]
  S --> P[LangGraph planner]
  P --> L[Local rules or optional Gemini]
  L --> V[Pydantic validation]
  V --> D[Pandas tools]
  D --> C[Check results]
  C -->|One repair| P
  C -->|Rows or clarification| UI
  API --> DB[Supabase event totals]
```

- **demo.py** checks rectangular UTF-8 data, profiles columns, isolates sessions and serves the Next.js export in **web/**. The interface uses TypeScript and Tailwind.
- **workspace/sample.py** generates three deterministic 360-row examples with seed 42. Sales, financial transactions and customer activity are synthetic.
- **workspace/agent.py** retains one successful plan. The optional Gemini planner sees the question, schema and previous plan including filter values. It can propose arguments only. A local planner handles ordinary requests and cloud outages.
- **workspace/tools.py** permits one exact filter, preview, missing counts, grouped statistics, rankings, monthly trends, first-to-last monthly change and Pearson correlations. Pandas computes the numbers. The response describes the first result and exposes the underlying table. No arbitrary code or SQL can run through the public API.

## Evaluation

[First run](reports/first-workspace.json) · [Regression run](reports/workspace.json) · [Evaluation script](evaluate_workspace.py)

The local planner matched **41/42** authored cases initially. “Bottom 2 regions by revenue” exposed an ambiguity between a grouping column and a measure. After fixing grouping precedence the same suite matched **42/42**, including **33/33** executed and numerically correct analyses, nine expected clarifications and **4/4** recoverable spelling cases. Mean local runtime was **2.15 ms** excluding network, chart rendering and Gemini. SQLite and Python statistics supplied independent references. This regression suite measures known cases. A separate [transport evaluation](reports/transport.json) uses 275 new synthetic trips, seed 2026 and [32 fresh questions](evaluate_holdout.py) written after freezing the planner at eb976a3. The first run matched 32/32 decisions, 24/24 executed calculations and 3/3 designated spelling recoveries. Eight cases required clarification. Mean local planner and execution time was 2.215 ms. The references use the same tolerances as the first suite (absolute 1e-5, relative 1e-7). Both suites are author-designed and exclude multi-turn accuracy and cloud planning. Results do not predict performance on arbitrary files.

## Run locally

Use Python 3.12, uv and Node 22. Credentials are optional.

```sh
uv venv .demo --python 3.12
uv pip install --python .demo/bin/python -r requirements-demo.txt pytest
.demo/bin/python -m pytest -q tests/test_workspace.py
.demo/bin/python evaluate_workspace.py
.demo/bin/python evaluate_holdout.py
(cd web && npm ci && npm run build)
.demo/bin/python -m uvicorn demo:app --port 8000
```

Open http://localhost:8000 or /docs. GET /datasets lists examples. POST /sample with `{"name":"sales"}` or POST raw CSV to /upload with Content-Type text/csv. Use the returned token as an Authorization Bearer header on GET /dataset-summary, POST /chat with `{"question":"Total revenue by region","cloud":false}` and DELETE /session. GET /metrics serves the saved evaluation.

## Hosting and data handling

Use render.yaml for a single free Python worker with bash build.sh. Apply supabase/001_counts.sql for optional daily event counts. Set SUPABASE_URL and SUPABASE_SERVICE_KEY only on the backend. Optional Gemini 3.1 Flash-Lite planning requires a free project with GEMINI_API_KEY and GEMINI_FREE_ONLY=1. There are eight attempts per process per UTC day, resetting on restart. No credentials belong in the web build. For a separate Vercel frontend deploy web/ with NEXT_PUBLIC_API_URL set to the API origin and set ALLOWED_ORIGINS on the API to the exact frontend origin.

Use non-sensitive data only. Limits are 1 MB, 5,000 rows, 30 columns and 50,000 cells. Sessions expire after 15 minutes or on restart. A periodic sweep frees expired entries. Reset deletes the associated entry. Questions and files stay out of the usage database. Cloud planning is opt-in. The server limits concurrent work, rejects malformed input and allows one repair. Ambiguity, invalid dates and unsupported requests can require clarification. Confirm the displayed plan before relying on a result. Future work includes unit-aware calculations, a blind evaluation and shared expiring storage for multiple workers.

## Separate local PostgreSQL lab

The original Olist analysis path lives in src/analyst, api/, decision/, insights/ and frontend/. It uses a guarded PostgreSQL reader, Streamlit and Plotly. It has a different dataset, API and evaluation. The saved generalization study matched 30/36 with local verification. Its question set and results are included for the lab dashboard. Data and experiment traces stay outside the release.

See [data setup](data/README.md) and [schema](docs/data_dictionary.md). From the repository root, use a separate local environment on macOS.

```sh
uv sync --locked
uv sync --project app --locked
sh scripts/build_postgres.sh
uv run python scripts/local_postgres.py start
uv run python scripts/download_data.py
uv run python scripts/ingest_data.py
uv run python scripts/inspect_database.py
uv run --project app --locked python -m uvicorn api.main:app --host 127.0.0.1 --port 8765 --no-access-log
# In another terminal
uv run --project app --locked python -m streamlit run frontend/app.py --server.address 127.0.0.1 --server.port 8512
```
