import { ArrowUpRight, Layers, LoaderCircle } from "lucide-react";
import { Button } from "../components/ui/button";
export { Button };
export function Head({
  labels,
  page,
  change,
}: {
  labels: string[];
  page: number;
  change: (v: number) => void;
}) {
  return (
    <header>
      <div className="wrap flex items-center gap-6">
        <strong className="brand">
          <span>
            <Layers size={21} />
          </span>
          Pivot
        </strong>
        <nav>
          {labels.map((l, i) => (
            <button key={i} aria-pressed={page === i} onClick={() => change(i)}>
              {l}
            </button>
          ))}
        </nav>
        <a
          className="github"
          href="https://github.com/saccinzz22/agentic-data-analyst"
          target="_blank"
          rel="noreferrer"
        >
          GitHub
          <ArrowUpRight size={15} />
        </a>
      </div>
    </header>
  );
}
export function Wait() {
  return (
    <div className="wait" role="status">
      <LoaderCircle size={17} className="animate-spin" />
      Working… A sleeping service may need a minute to start.
    </div>
  );
}
export async function api(path: string, init?: RequestInit) {
  let r;
  try {
    r = await fetch((process.env.NEXT_PUBLIC_API_URL || "") + path, {
      ...init,
      signal: AbortSignal.timeout(95000),
    });
  } catch {
    throw Error("Service unavailable. If it is waking up, retry in a minute.");
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok)
    throw Error(
      typeof body.detail === "string"
        ? body.detail
        : "Request failed. Check the inputs or try again shortly.",
    );
  return body;
}
export function post(
  path: string,
  body: unknown,
  headers: Record<string, string> = {},
) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}
