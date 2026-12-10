import { memo, useState } from "react";
import { api } from "../lib/api";
import { firstName } from "../lib/format";
import type { LeaveRequest } from "../lib/types";
import { Slip, type StampTone } from "./Slip";
import { useToast } from "./Toast";

interface Props {
  managerId: number;
  items: LeaveRequest[] | null;
  error: string | null;
  onChanged: () => void;
  onRetry: () => void;
}

/**
 * One pending request with Approve and Reject. Reject opens an optional note.
 * If any policy check fails, the button reads "Approve anyway".
 */
function ApprovalItem({ req, managerId, onChanged }: { req: LeaveRequest; managerId: number; onChanged: () => void }) {
  const toast = useToast();
  const [rejecting, setRejecting] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [stamp, setStamp] = useState<{ label: string; tone: StampTone } | null>(null);
  const failed = req.checks.some((c) => !c.ok);

  async function decide(decision: "approve" | "reject") {
    setBusy(true);
    try {
      await api.decide(req.id, managerId, decision, note.trim());
      const approved = decision === "approve";
      setStamp({ label: approved ? "Approved" : "Rejected", tone: approved ? "approve" : "reject" });
      toast(`${approved ? "Approved" : "Rejected"} ${firstName(req.employee)}'s leave.`);
      window.setTimeout(onChanged, 1400); // let the stamp land before the slip leaves
    } catch (e) {
      toast((e as Error).message, "error");
      setBusy(false);
      // Reload anyway, so the list matches the server's current state.
      onChanged();
    }
  }

  return (
    <Slip req={req} stamp={stamp}>
      {!stamp && !rejecting && (
        <>
          <button className={`btn ${failed ? "btn-warn" : "btn-approve"}`} disabled={busy} onClick={() => decide("approve")}>
            {failed ? "Approve anyway" : "Approve"}
          </button>
          <button className="btn btn-quiet" disabled={busy} onClick={() => setRejecting(true)}>Reject</button>
        </>
      )}
      {!stamp && rejecting && (
        <form className="reject-form" onSubmit={(e) => { e.preventDefault(); decide("reject"); }}>
          <label>
            Reason for {firstName(req.employee)} <span className="optional">(optional)</span>
            <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={500} autoFocus />
          </label>
          <div className="row">
            <button type="submit" className="btn btn-reject" disabled={busy}>Reject leave</button>
            <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => setRejecting(false)}>Back</button>
          </div>
        </form>
      )}
    </Slip>
  );
}

/** Pending-approvals panel for the signed-in manager: error, loading, empty, or a list of slips. */
export const Approvals = memo(function Approvals({ managerId, items, error, onChanged, onRetry }: Props) {
  if (error) {
    return <div className="panel-msg">Couldn't load approvals: {error} <button className="link" onClick={onRetry}>Try again</button></div>;
  }
  if (!items) return <div className="panel-msg">Loading requests…</div>;
  if (!items.length) {
    return <div className="panel-msg">Nothing waiting for you. New requests from your team appear here as they come in.</div>;
  }
  return (
    <div className="slips">
      {items.map((r) => <ApprovalItem key={r.id} req={r} managerId={managerId} onChanged={onChanged} />)}
    </div>
  );
});
