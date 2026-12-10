import { lazy, memo, Suspense, useState } from "react";
import { api } from "../lib/api";
import { firstName } from "../lib/format";
import { renderMarkdown } from "../lib/markdown";
import type { Action, ActionStatus, Citation, UIMessage } from "../lib/types";
import { Slip } from "./Slip";
import { Steps } from "./Steps";
import { useToast } from "./Toast";

// Loaded on demand, so the chart library is only downloaded once a chart is shown.
const ChartView = lazy(() => import("./ChartView"));

/** Where a citation points, e.g. "<section>, page 3"; empty when neither is known. */
function where(c: Citation): string {
  return [c.section, c.page ? `page ${c.page}` : null].filter(Boolean).join(", ");
}

/**
 * Small numbered link for an inline [n] marker. Opens the source file at its page;
 * hovering shows the title and quoted passage.
 */
function CiteChip({ c }: { c: Citation }) {
  return (
    <a className="cite" href={api.fileUrl(c.document_id, c.page)} target="_blank" rel="noreferrer"
      title={`${c.title}${where(c) ? `, ${where(c)}` : ""}\n\n${c.snippet}`} aria-label={`Source ${c.n}: ${c.title}`}>
      {c.n}
    </a>
  );
}

/** Numbered source list under an answer; each item expands to show the quoted passage. */
function Sources({ citations }: { citations: Citation[] }) {
  return (
    <section className="sources" aria-label="Sources">
      <h4>Sources</h4>
      <ol>
        {citations.map((c) => (
          <li key={c.n} value={c.n}>
            <details>
              <summary>
                <a href={api.fileUrl(c.document_id, c.page)} target="_blank" rel="noreferrer">{c.title}</a>
                {where(c) && <span className="where">{where(c)}</span>}
              </summary>
              <blockquote>{c.snippet}</blockquote>
            </details>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Note shown once a proposal is no longer waiting. Confirmed shows a stamp instead. */
const DONE: Record<Exclude<ActionStatus, "proposed">, string> = {
  confirmed: "", dismissed: "Cancelled. Nothing was changed.", expired: "This proposal expired. Ask again to prepare a new one.",
};

/**
 * A decision the assistant prepared, shown as a slip with Confirm and Cancel.
 * Only Confirm approves or rejects. If the server says the proposal expired the slip shows
 * that; if the request was already decided, the approvals list is refreshed.
 */
function ActionSlip({ action, managerId, onResolved }: { action: Action; managerId: number; onResolved: () => void }) {
  const toast = useToast();
  const [status, setStatus] = useState<ActionStatus>(action.status ?? "proposed");
  const [busy, setBusy] = useState(false);
  const approve = action.decision === "approve";
  const name = firstName(action.request.employee);

  async function resolve(confirm: boolean) {
    setBusy(true);
    try {
      if (confirm) {
        await api.confirmAction(action.action_id, managerId);
        toast(`${approve ? "Approved" : "Rejected"} ${name}'s leave.`);
        setStatus("confirmed");
      } else {
        await api.dismissAction(action.action_id, managerId);
        setStatus("dismissed");
      }
      onResolved();
    } catch (e) {
      const msg = (e as Error).message;
      toast(msg, "error");
      if (/expired/i.test(msg)) setStatus("expired");
      if (/already/i.test(msg)) onResolved();
    } finally {
      setBusy(false);
    }
  }

  return (
    <Slip
      req={action.request}
      heading={status === "proposed" ? `Ready to ${action.decision} ${name}'s leave. Nothing changes until you confirm.` : null}
      stamp={status === "confirmed" ? { label: approve ? "Approved" : "Rejected", tone: approve ? "approve" : "reject" } : null}
    >
      {status === "proposed" && (
        <>
          <button className={`btn ${approve ? "btn-approve" : "btn-reject"}`} disabled={busy} onClick={() => resolve(true)}>
            {approve ? "Confirm approval" : "Confirm rejection"}
          </button>
          <button className="btn btn-quiet" disabled={busy} onClick={() => resolve(false)}>Cancel</button>
          {action.note && <p className="slip-note">Note to {name}: {action.note}</p>}
        </>
      )}
      {status !== "proposed" && status !== "confirmed" && <p className="slip-note">{DONE[status]}</p>}
    </Slip>
  );
}

interface Props {
  msg: UIMessage;
  managerId: number;
  onActionResolved: () => void;
}

/**
 * One assistant reply: tool steps, a working indicator, the answer with citation chips,
 * charts, action slips and sources. memo skips re-rendering messages that did not change
 * while another one is streaming.
 */
export const AssistantMessage = memo(function AssistantMessage({ msg, managerId, onActionResolved }: Props) {
  return (
    <div className="msg msg-assistant" aria-busy={msg.pending}>
      <Steps steps={msg.steps} />
      {msg.pending && !msg.content && (
        <p className="working"><span className="pulse" aria-hidden="true" />{msg.working ?? "Thinking…"}</p>
      )}
      {msg.content && <div className="answer">{renderMarkdown(msg.content, msg.citations, (c) => <CiteChip key={c.n} c={c} />)}</div>}
      {msg.error && (
        <p className="answer-error" role="alert">{msg.error}</p>
      )}
      {msg.charts.map((c, i) => (
        <Suspense key={i} fallback={<div className="chart chart-loading">Drawing the chart…</div>}>
          <ChartView chart={c} />
        </Suspense>
      ))}
      {msg.actions.map((a) => <ActionSlip key={a.action_id} action={a} managerId={managerId} onResolved={onActionResolved} />)}
      {msg.citations.length > 0 && !msg.pending && <Sources citations={msg.citations} />}
    </div>
  );
});
