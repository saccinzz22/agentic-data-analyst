# Local application and API

[Setup and launch](../README.md#separate-local-postgresql-lab) · [Business definitions](data_dictionary.md)

The Python package under `src/analyst` and the root dependency lock reproduce the original studies. The application installs that package into a second uv environment and runs the [extended analyst](../insights/agent.py) from the repository root. The original CLI continues to use the earlier verified graph.

```mermaid
flowchart TD
    UI[Streamlit] -->|Loopback JSON| API[FastAPI]
    API -->|evaluation| H[Check report digests and load saved metrics]
    API -->|overview| O[Nine independent verified analyses]
    API -->|analyse| S[Bounded session history]
    S -->|reuse answer| C[Validate chart and evidence]
    S -->|new or revised question| P[Plan and resolve metric]
    O --> P
    P -->|unclear or disallowed| F[Return status and explanation]
    P --> I[Inspect selected schema and keys]
    I -->|verified| E[Compile component SQL]
    I -->|audit| M[Structured local Ollama draft]
    I -->|gemini| G[Gemini 3.8 Flash proposal]
    G --> R[Validate SQL, run read-only query and review semantics]
    R -->|independent formula available| X[Recalculate and compare complete tables]
    X -->|agrees| C
    X -->|conflict| B{Correction left?}
    R -->|no formula and checks pass| Y[Link numbers to aggregate result cells]
    Y --> C
    R -->|recoverable problem| B
    B -->|yes| G
    B -->|no| F
    R -->|no usable draft and supported scope| E
    M --> D[Validate draft and attempt read]
    D -->|known measure| E
    D -->|eligible error without contract and budget left| M
    D -->|no independent check available| F
    E --> V[Validate and execute read-only SQL]
    V --> A[Check grain and compute results]
    A --> C
    C --> F
```

## HTTP contract

The [typed models](../api/models.py) are exposed in [local OpenAPI](http://127.0.0.1:8765/docs). The [routes](../api/main.py) use one lazily initialized [service](../api/service.py). Routes that read evaluation artifacts have no dependency on the live database.

| Method and path | Input | Result |
|---|---|---|
| GET `/health` | None | Readiness and database flag. HTTP 503 on missing or inconsistent schema or reader failure. |
| GET `/providers` | None | Gemini configuration status only. No network call or credentials. |
| GET `/schema` | None | Map of permitted live tables to the meaning of one row. |
| POST `/analyse` | Question plus optional session, mode and chart preference | Status, answer, insights, limitations, assumptions, results, SQL, sources, evidence, chart, diagnostics, stage names and usage. |
| POST `/session/reset` | JSON with `session_id` | Clears that session. Repeated resets are safe. |
| GET `/overview` | None | Seven scalar metrics, 2017 monthly revenue, full-snapshot category ranking, SQL and timing. Any unverified input prevents the combined overview. |
| GET `/evaluation` | None | Earlier summary, current paired aggregates and examples after SHA-256 checks. HTTP 503 on missing or changed evidence. |

Example request to `POST /analyse`

```json
{
  "question": "Monthly item revenue in 2017",
  "session_id": "demo-01",
  "mode": "verified",
  "chart_preference": "line"
}
```

- Use 2–1,500 characters. Extra fields, raw SELECT input, invalid options and invalid session IDs produce a sanitized HTTP 422. The actual database boundary validates every generated query independently of input screening.
- Supply an opaque 1–80 character session ID using letters, digits, hyphens or underscores, or reuse the returned generated ID. The most recent two verified turns are stored for up to 32 sessions with least-recently-used eviction. Restarting the API forgets them. The UI separately retains up to six turns for display. Year changes and chart requests need a prior verified result. Comparable full-year requests for 2017 and 2018 rerun both calculations on January–July. If a new measure cannot be aligned automatically, ask both questions with explicit matching months.
- `verified` uses the rule-based resolver and no inference. `audit` can request a CPU-only Ollama draft. A recognized measure still uses a separate component query for the answer. Without a verified metric the graph can test and repair SQL in audit mode but withholds draft rows. No model or connection parameters are accepted through HTTP.
- `gemini` runs the [Gemini 3.8 Flash workflow](../api/gemini.py). A hosted turn may use one initial call and one recovery attempt. The workflow can retry a transient connection or service failure or correct a recoverable SQL or semantic error. It never retries HTTP 429. Correction inputs are the original public question, model SQL and diagnostic codes or fixed SQL hints. Database results stay local. The spending cap must be zero and account billing disabled.
- The planner checks safety and ambiguity before schema inspection. The old parser can provide an independent calculation when [scope checks](../decision/scope.py) preserve the question's constraints. A valid analytical request can also proceed without that formula. [SQL review](../decision/review.py) checks joins, aggregate structure, selected filters, periods, identities, requested grouping and rank limits. These checks are heuristic. They cannot prove that every predicate has the requested meaning.
- `verified` includes independently computed answers and labeled local fallbacks when no usable draft exists. An unresolved disagreement with a returned table produces `unverified` and no numerical answer. The `checked` result uses the aggregate SQL cells directly when there is no independent formula. It supports one measure and at most one dimension. The UI labels that evidence level. Only independently verified turns enter session history.
- Switching between hosted and local analysis selects a separate context under the same session ID. Reset clears both. A period change in a Gemini conversation may send the previous Gemini question with the new year. A chart redraw or common-window realignment runs locally.
- Chart preferences are `auto`, `none`, `bar`, `line`, `table`, `scatter`, `histogram` and `donut`. A scalar or unsuitable chart may yield no spec. The results grid remains available. Top-k shares cannot use a donut because the denominator would omit categories.
- Treat `status` as the business outcome. For `verified` results, `results.columns` and `results.rows` describe the final grid. Each evidence entry carries component SQL, a grid, a formula, claims and zero-based source indices local to that entry. A comparison carries one entry per year. Chart-only reuse reports zero new queries and can include earlier SQL. Audit SQL can include a draft. Use `evidence[].sql` to identify the statements behind verified values.
- Clarifications, refusals, unavailable evidence and unsupported questions can be valid HTTP responses. A 200 alone provides no correctness guarantee. Inspect `status` before rendering a number. API-level failures and lock contention can return 503. Session mutations serialize with a three-second lock wait. Use one Uvicorn worker.

## Boundaries and observability

The reader verifies the role before use, checks keys and column names on selected tables, and sends validated PostgreSQL to a read-only transaction. A query can return at most 500 rows. A sentinel row signals truncation. Statement time is capped at five seconds and lock time at one second. The graph permits at most three analytical query attempts, two corrections and three provider attempts under configuration. The default provider budget is two attempts. A comparison can issue two independent evidence reads and the overview contains nine separate analyses. Socket timeouts are capped at 180 seconds for Gemini and 60 seconds for an Ollama audit. The UI allows 22 seconds for ordinary requests, 425 seconds for Gemini and 205 seconds for Ollama audits.

Structured application events go to Uvicorn logging. Each includes the request ID returned in `X-Request-ID`, route, HTTP and workflow status, model, stage names, validation summary, query and retry counts, SQL duration, total time and usage. SQL timings reflect recorded analytical executions, excluding schema inspection. Retry count covers provider attempts after the first, including transport retries. Questions, session IDs, returned rows, private model reasoning and credentials are excluded. Disable Uvicorn access logging as shown in the README. Redirect output to a private ignored file if desired. Evaluation evidence and operational logs have different sensitivity and retention needs.

The [manifest](../api/report_manifest.json) detects changes to the artifacts served by [the report reader](../api/reports.py). It cannot establish authorship if both files and manifest are replaced. The public release includes selected study outputs. Raw replay traces stay outside this release. The analysis path does not read reference answers.

## Operations

If readiness fails, run `uv run python scripts/local_postgres.py status` and `uv run python scripts/inspect_database.py` from the root. Keep the generated reader password and project database paired. For model failures, check `OLLAMA_HOST=127.0.0.1:11435 ollama list` and the configured local model. The default analyst can work while Ollama is stopped. A missing evaluation file requires restoring the matching release artifacts. Regenerating a digest alone would defeat the integrity check.

The app is intended for one local user. Session IDs are context keys, with no authentication. Before exposing any endpoint beyond loopback, require TLS, authenticated identities, per-user session ownership, data authorization, request-size and rate limits, concurrency quotas, log retention controls, origin restrictions and review of SQL and evidence visibility. Multiple workers would need shared, expiring session storage and consistent locking. Only the separate CSV workspace is deployed publicly.
