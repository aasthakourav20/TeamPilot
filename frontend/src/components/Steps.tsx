import { memo, useState } from "react";
import { plural } from "../lib/format";
import type { Step, ToolCallStep, ToolResultStep } from "../lib/types";

/** Past-tense label for each agent tool, used in the step list. */
export const TOOL_LABEL: Record<string, string> = {
  run_sql: "Queried the HR database",
  search_documents: "Searched company documents",
  make_chart: "Built a chart",
  get_leave_request: "Looked up the leave request",
  propose_leave_decision: "Prepared a decision for you to confirm",
};

/** "Busy" text shown while the agent runs each tool. */
export const TOOL_WORKING: Record<string, string> = {
  run_sql: "Querying the HR database…",
  search_documents: "Searching company documents…",
  make_chart: "Building the chart…",
  get_leave_request: "Looking up the leave request…",
  propose_leave_decision: "Preparing the decision…",
};

/** A tool call and its result (no result yet while the tool is running). */
type Pair = { call: ToolCallStep; result?: ToolResultStep };

/** Match each tool result to the most recent unanswered call of the same tool. */
function pairs(steps: Step[]): Pair[] {
  const out: Pair[] = [];
  for (const s of steps) {
    if (s.type === "tool_call") out.push({ call: s });
    else {
      const open = [...out].reverse().find((p) => !p.result && p.call.name === s.name);
      if (open) open.result = s;
    }
  }
  return out;
}

/** One-line summary such as "2 database queries, 1 chart, 1 retry". Each failed result counts as a retry. */
function summary(ps: Pair[]): string {
  const n = (name: string) => ps.filter((p) => p.call.name === name).length;
  const parts = [
    n("run_sql") && plural(n("run_sql"), "database query", "database queries"),
    n("search_documents") && plural(n("search_documents"), "document search", "document searches"),
    n("get_leave_request") && plural(n("get_leave_request"), "request lookup"),
    n("make_chart") && plural(n("make_chart"), "chart"),
    n("propose_leave_decision") && plural(n("propose_leave_decision"), "prepared decision"),
  ].filter(Boolean);
  const fixes = ps.filter((p) => p.result && !p.result.ok).length;
  return `${parts.join(", ") || plural(ps.length, "step")}${fixes ? `, ${plural(fixes, "retry", "retries")}` : ""}`;
}

/** Preview of SQL results: the first 8 rows as a table. */
function Rows({ data }: { data: Record<string, unknown> }) {
  const rows = (data.rows as Record<string, unknown>[] | undefined) ?? [];
  const cols = (data.columns as string[] | undefined) ?? Object.keys(rows[0] ?? {});
  if (!rows.length) return <p className="step-note">No rows matched.</p>;
  const shown = rows.slice(0, 8);
  return (
    <div className="step-rows">
      <table>
        <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>{shown.map((r, i) => <tr key={i}>{cols.map((c) => <td key={c}>{String(r[c] ?? "")}</td>)}</tr>)}</tbody>
      </table>
      {rows.length > shown.length && <p className="step-note">Showing {shown.length} of {plural(rows.length, "row")}.</p>}
    </div>
  );
}

/** One step: what the tool did, its SQL or search text, and a short preview or the error. */
function Detail({ call, result }: Pair) {
  const sql = (call.args.query as string | undefined) && ["run_sql", "make_chart"].includes(call.name)
    ? String(call.args.query) : null;
  const data = result?.data ?? {};
  return (
    <li className={`step${result && !result.ok ? " step-failed" : ""}`}>
      <p className="step-title">{TOOL_LABEL[call.name] ?? call.name}</p>
      {sql && <pre className="sql"><code>{sql}</code></pre>}
      {call.name === "search_documents" && <p className="step-note">Looked for “{String(call.args.query ?? "")}”</p>}
      {call.name === "get_leave_request" && (
        <p className="step-note">For {String(call.args.employee_name ?? `request #${call.args.request_id}`)}</p>
      )}
      {!result && <p className="step-note">Working…</p>}
      {result && !result.ok && <p className="step-error">{String(data.error ?? "Failed")}. The assistant can correct this and try again.</p>}
      {result?.ok && call.name === "run_sql" && <Rows data={data} />}
      {result?.ok && call.name === "search_documents" && (
        <p className="step-note">{plural(((data.results as unknown[]) ?? []).length, "passage")} found.</p>
      )}
    </li>
  );
}

/** "How I got this": every tool call, with the SQL and a preview of what came back. */
export const Steps = memo(function Steps({ steps }: { steps: Step[] }) {
  const [open, setOpen] = useState(false);
  const ps = pairs(steps);
  if (!ps.length) return null;
  return (
    <div className="steps">
      <button className="steps-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="chev" aria-hidden="true" />
        {open ? "Hide how I got this" : `How I got this: ${summary(ps)}`}
      </button>
      {open && <ol className="step-list">{ps.map((p, i) => <Detail key={i} {...p} />)}</ol>}
    </div>
  );
});
