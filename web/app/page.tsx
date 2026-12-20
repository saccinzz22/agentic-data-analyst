"use client";
import { useRef, useState } from "react";
import {
  ShoppingBag,
  Users,
  Landmark,
  FileUp,
  ArrowUpRight,
  RotateCcw,
  Download,
  CornerDownRight,
  Table2,
  ChartColumn,
} from "lucide-react";
import {
  BarChart,
  Bar,
  LineChart,
  Line,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Head, Wait, Button, post, api } from "./ui";
import scores from "./metrics.json";
type Row = Record<string, string | number | null>;
type Dataset = {
  token: string;
  name: string;
  size: number;
  schema: Row[];
  preview: Row[];
  questions: string[];
};
type Reply = {
  answer: string;
  rows: Row[];
  steps: string[];
  elapsed_ms: number;
  status: string;
  chart: string;
  plan?: Record<string, string | number | boolean>;
  question: string;
};
const samples = [
  { name: "sales", label: "Online sales", Icon: ShoppingBag },
  { name: "transactions", label: "Transactions", Icon: Landmark },
  { name: "customers", label: "Customers", Icon: Users },
];
function Grid({ rows }: { rows: Row[] }) {
  const [sort, set] = useState(""),
    [desc, flip] = useState(false);
  if (!rows.length) return null;
  const columns = Object.keys(rows[0]);
  const ordered = sort
    ? [...rows].sort(
        (a, b) =>
          String(a[sort]).localeCompare(String(b[sort]), "en", {
            numeric: true,
          }) * (desc ? -1 : 1),
      )
    : rows;
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {columns.map((k) => (
              <th key={k}>
                <button
                  onClick={() => {
                    set(k);
                    flip(sort === k && !desc);
                  }}
                >
                  {k}
                  {sort === k ? (desc ? " ↓" : " ↑") : " ↕"}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {ordered.map((r, i) => (
            <tr key={i}>
              {columns.map((k) => (
                <td key={k}>{r[k] ?? "—"}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
function Result({ r }: { r: Reply }) {
  const [grid, show] = useState(r.chart === "table");
  const keys = Object.keys(r.rows[0] || {});
  const axes = (
    <>
      <CartesianGrid vertical={false} stroke="#e8e6f3" />
      <XAxis dataKey={keys[0]} tick={{ fontSize: 11 }} tickMargin={6} />
      <YAxis width={64} tick={{ fontSize: 12 }} />
      <Tooltip />
    </>
  );
  return (
    <section className="panel mt-4">
      <div className="flex items-start justify-between gap-2">
        <h2>{r.question}</h2>
        <small>{r.elapsed_ms.toFixed(0)} ms</small>
      </div>
      <p className="break-words">{r.answer}</p>
      {r.status === "ok" ? (
        <>
          <div className="flex items-center gap-1 my-3 flex-wrap">
            {r.chart !== "table" && (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  aria-pressed={!grid}
                  onClick={() => show(false)}
                >
                  <ChartColumn size={14} />
                  Chart
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  aria-pressed={grid}
                  onClick={() => show(true)}
                >
                  <Table2 size={14} />
                  Table
                </Button>
              </>
            )}
            <a
              className="text-sm flex items-center gap-2 ml-auto"
              download="analysis.json"
              href={
                "data:application/json;charset=utf-8," +
                encodeURIComponent(JSON.stringify(r.rows, null, 2))
              }
            >
              <Download size={16} />
              Export JSON
            </a>
          </div>
          {grid ? (
            <Grid rows={r.rows} />
          ) : (
            <>
              <div className="mini">
                {keys[1]} by {keys[0]}
              </div>
              <ResponsiveContainer width="100%" height={245}>
                {r.chart === "line" ? (
                  <LineChart data={r.rows}>
                    {axes}
                    <Line
                      type="linear"
                      dataKey={keys[1]}
                      stroke="#5644b3"
                      strokeWidth={3}
                    />
                  </LineChart>
                ) : (
                  <BarChart data={r.rows}>
                    {axes}
                    <Bar
                      dataKey={keys[1]}
                      fill="#6857c3"
                      radius={[4, 4, 0, 0]}
                      maxBarSize={76}
                    />
                  </BarChart>
                )}
              </ResponsiveContainer>
            </>
          )}
        </>
      ) : (
        <div className="mini mt-3">
          Try one of the suggested questions or specify a measure and grouping.
        </div>
      )}
      <details className="mini mt-4">
        <summary>Analysis steps</summary>
        {r.steps.join(" → ")}
        <p>
          {Object.entries(r.plan || {})
            .filter(([, v]) => v != null)
            .map(([k, v]) => k + " = " + v)
            .join(" · ")}
        </p>
      </details>
    </section>
  );
}
export default function Page() {
  const [page, change] = useState(0),
    [dataset, set] = useState<Dataset>(),
    [busy, wait] = useState(false),
    [error, warn] = useState(""),
    [question, type] = useState(""),
    [history, log] = useState<Reply[]>([]),
    [cloud, setCloudMode] = useState(false),
    [available, enable] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  function headers() {
    return { Authorization: "Bearer " + dataset?.token };
  }
  async function reset() {
    const auth = headers();
    set(undefined);
    log([]);
    type("");
    warn("");
    setCloudMode(false);
    if (file.current) file.current.value = "";
    if (dataset)
      try {
        // Finish the deletion even if the user reloads as soon as the form clears.
        await api("/session", {
          method: "DELETE",
          headers: auth,
          keepalive: true,
        });
      } catch {
        warn(
          "Cleared on this device. Server data expires automatically within 15 minutes.",
        );
      }
  }
  async function load(name: string, f?: File) {
    if (f && (!/\.csv$/i.test(f.name) || f.size > 1000000)) {
      warn("Choose a CSV no larger than 1 MB.");
      return;
    }
    wait(true);
    await reset();
    try {
      const d = f
        ? await api("/upload", {
            method: "POST",
            headers: { "Content-Type": "text/csv" },
            body: f,
          })
        : await post("/sample", { name });
      set(d);
      enable((await api("/health")).gemini);
    } catch (e) {
      warn((e as Error).message);
    } finally {
      wait(false);
    }
  }
  async function ask(q: string) {
    if (!dataset || busy) return;
    wait(true);
    warn("");
    try {
      const r = await post("/chat", { question: q, cloud }, headers());
      log([{ ...r, question: q }, ...history].slice(0, 4));
      type("");
    } catch (e) {
      warn((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <>
      <Head
        labels={["Workspace", "Evaluation", "Methodology"]}
        page={page}
        change={change}
      />
      <main>
        <div hidden={page !== 0}>
          <div className="grid gap-5 md:grid-cols-[256px_minmax(0,1fr)] items-start">
            <aside className="panel">
              <div className="kicker">Datasets</div>
              <div className="my-4 grid gap-2">
                {samples.map(({ name, label, Icon }) => (
                  <Button
                    key={name}
                    variant="outline"
                    disabled={busy}
                    className="justify-start"
                    aria-pressed={dataset?.name === name}
                    onClick={() => load(name)}
                  >
                    <Icon size={17} />
                    {label}
                  </Button>
                ))}
              </div>
              <input
                aria-label="CSV file"
                type="file"
                hidden
                ref={file}
                accept=".csv,text/csv"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) load("upload", f);
                }}
              />
              <Button
                className="w-full border-dashed"
                variant="outline"
                disabled={busy}
                onClick={() => file.current?.click()}
              >
                <FileUp size={16} />
                Upload CSV
              </Button>
              <p className="mini">UTF-8 · 1 MB · 5,000 rows max</p>
              <hr className="my-4 border-slate-200" />
              <p className="mini">
                Use non-sensitive data. Files stay in server memory for up to 15
                minutes. Reset clears your session.
              </p>
              <Button
                variant="ghost"
                disabled={busy}
                className="mt-2"
                onClick={reset}
              >
                <RotateCcw size={15} />
                Reset session
              </Button>
            </aside>
            <div className="min-w-0">
              <h1>
                {dataset
                  ? dataset.name === "Your CSV"
                    ? dataset.name
                    : samples.find((s) => s.name === dataset.name)?.label
                  : "Explore your data"}
              </h1>
              {!dataset ? (
                <>
                  <p>
                    Select a synthetic dataset or upload a CSV to ask a
                    question.
                  </p>
                  {!busy && (
                    <div className="panel mt-6">
                      <div className="kicker">Start with a sample</div>
                      <h2 className="my-4">
                        What can you learn from 360 orders?
                      </h2>
                      <p>
                        See revenue by product, compare regions or track monthly
                        sales. Every number comes from a calculation you can
                        inspect.
                      </p>
                      <Button className="mt-6" onClick={() => load("sales")}>
                        Open online sales <ArrowUpRight size={16} />
                      </Button>
                    </div>
                  )}
                </>
              ) : (
                <>
                  <p>
                    {dataset.size.toLocaleString()} rows ·{" "}
                    {dataset.schema.length} columns ·{" "}
                    {dataset.schema.reduce((a, r) => a + Number(r.missing), 0)}{" "}
                    missing cells
                  </p>
                  <details className="panel mt-4">
                    <summary>Dataset preview and column summary</summary>
                    <p className="mini">First {dataset.preview.length} rows</p>
                    <Grid rows={dataset.preview} />
                    <h3 className="mt-5">Column summary</h3>
                    <Grid rows={dataset.schema} />
                  </details>
                  <form
                    className="panel mt-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      ask(question);
                    }}
                  >
                    <div className="flex gap-2 flex-wrap">
                      <input
                        aria-label="Question"
                        minLength={3}
                        maxLength={300}
                        className="flex-1 min-w-44"
                        placeholder="Ask a question about this table"
                        value={question}
                        onChange={(e) => type(e.target.value)}
                      />
                      <Button
                        type="submit"
                        disabled={busy || question.trim().length < 3}
                      >
                        Analyze <ArrowUpRight size={16} />
                      </Button>
                    </div>
                    {available && (
                      <label className="mini mt-3 flex items-start gap-2">
                        <input
                          type="checkbox"
                          className="mt-1"
                          checked={cloud}
                          onChange={(e) => setCloudMode(e.target.checked)}
                        />
                        Use Gemini for planning. Sends the question, column
                        names, types and previous plan, including any filter
                        value. No data rows.
                      </label>
                    )}
                    <div className="flex flex-wrap gap-2 mt-4">
                      {dataset.questions.map((q) => (
                        <button
                          type="button"
                          className="suggest"
                          key={q}
                          disabled={busy}
                          onClick={() => ask(q)}
                        >
                          {q}
                        </button>
                      ))}
                    </div>
                  </form>
                  {history[0]?.plan?.metric &&
                    dataset.schema.some((c) => c.column === "region") &&
                    history[0].plan.group !== "region" &&
                    ["mean", "sum", "median"].includes(
                      String(history[0].plan.operation),
                    ) && (
                      <button
                        disabled={busy}
                        className="follow"
                        onClick={() => ask("Now by region")}
                      >
                        <CornerDownRight size={15} />
                        Now by region
                      </button>
                    )}
                </>
              )}
              {busy && <Wait />}
              {error && <div role="alert">{error}</div>}
              <div aria-live="polite">
                {history.map((r, i) => (
                  <Result key={r.question + r.elapsed_ms + i} r={r} />
                ))}
              </div>
            </div>
          </div>
        </div>
        {page === 1 ? (
          <article className="panel article">
            <div className="kicker">Local planner · synthetic datasets</div>
            <h1>How accurate are the answers?</h1>
            <p>
              41 of 42 cases matched on the first run. A grouping fix resolved a
              misread bottom-two ranking. These are regression results on the
              same questions.
            </p>
            <div className="grid grid-cols-2 gap-5 my-6">
              {[
                ["Correct outcomes", scores.correct + "/" + scores.n],
                [
                  "Analyses executed",
                  scores.executed + "/" + scores.answerable,
                ],
                [
                  "Correct calculations",
                  scores.numeric_correct + "/" + scores.answerable,
                ],
                ["Tool or clarification", scores.tool_matches + "/" + scores.n],
                ["Typo recovery", scores.recovered + "/" + scores.recoverable],
                ["Mean runtime", scores.mean_ms + " ms"],
              ].map(([k, v]) => (
                <div className="stat" key={k}>
                  <small>{k}</small>
                  <h2>{v}</h2>
                </div>
              ))}
            </div>
            <p>
              SQLite and standard-library statistics provide reference results.
              Nine cases require clarification or refusal. Runtime excludes
              transport, Gemini and chart rendering. This small authored suite
              does not establish accuracy on arbitrary uploads.
            </p>
          </article>
        ) : page === 2 ? (
          <article className="panel article">
            <h1>Inside an analysis</h1>
            <h2>Inspect and plan</h2>
            <p>
              FastAPI checks the file, then Pandas infers column types. A
              LangGraph workflow maps a question to a validated tool. The
              default planner uses explicit rules. Optional Gemini can propose
              structured arguments when enabled.
            </p>
            <h2>Compute and check</h2>
            <p>
              Pandas handles one exact filter, grouping, descriptive statistics
              and monthly trends. Growth compares totals in the first and last
              observed months. Correlations are Pearson coefficients. Try “total
              revenue by product where region = East”.
            </p>
            <h2>Scope and limits</h2>
            <p>
              One correction is allowed. Only the previous successful plan
              informs follow-ups. The browser shows up to four turns. Each table
              returns at most 50 rows. The server accepts 30 columns and 50,000
              cells. There is no arbitrary code or SQL execution. Daily
              aggregate usage counts exclude questions and data.
            </p>
          </article>
        ) : null}
      </main>
    </>
  );
}
