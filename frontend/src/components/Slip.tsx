import type { ReactNode } from "react";
import { formatDays, formatRange, plural } from "../lib/format";
import type { Check, LeaveRequest, Overlap } from "../lib/types";

/** Colour of the "Approved" / "Rejected" stamp. */
export type StampTone = "approve" | "reject";

/** Plain-language version of a backend check, built from the request's own numbers. */
export function checkText(check: Check, req: LeaveRequest): string {
  if (check.check === "balance") {
    const b = req.balance;
    if (!b) return req.leave_type_code === "LOP" ? "Unpaid leave, so no balance is needed." : check.detail;
    // The backend's pending total includes this request while it is pending; leave it out.
    const otherPending = b.pending - (req.status === "pending" ? req.days : 0);
    const free = b.remaining - otherPending;
    const extra = otherPending > 0 ? `, after ${plural(otherPending, "day")} in other pending requests` : "";
    return check.ok
      ? `${plural(free, "day")} of ${req.leave_type.toLowerCase()} free${extra}.`
      : `Only ${plural(free, "day")} of ${req.leave_type.toLowerCase()} free${extra}; asking for ${plural(req.days, "day")}.`;
  }
  if (check.check === "max_consecutive_days" && req.max_consecutive_days != null) {
    const limit = plural(req.max_consecutive_days, "day");
    return check.ok
      ? `Within the limit of ${limit} of ${req.leave_type.toLowerCase()} in a row.`
      : `${req.leave_type} allows at most ${limit} in a row; asking for ${plural(req.days, "day")}.`;
  }
  return check.detail;
}

/** "Aditi Chatterjee (Mon, 21 Dec; Tue, 22 Dec to Tue, 29 Dec), Priya Nair (... pending)" */
function awayText(overlap: Overlap[]): string {
  const byName = new Map<string, string[]>();
  for (const o of overlap) {
    const when = formatRange(o.start_date, o.end_date) + (o.status === "pending" ? ", pending" : "");
    byName.set(o.full_name, [...(byName.get(o.full_name) ?? []), when]);
  }
  return [...byName].map(([name, whens]) => `${name} (${whens.join("; ")})`).join(", ");
}

/** Tick or cross icon for a passed or failed check. */
function Mark({ ok }: { ok: boolean }) {
  return (
    <svg className={`mark ${ok ? "mark-ok" : "mark-bad"}`} viewBox="0 0 16 16" aria-label={ok ? "Passes" : "Fails"} role="img">
      {ok ? <path d="M3.5 8.5l3 3 6-7" /> : <path d="M4.5 4.5l7 7M11.5 4.5l-7 7" />}
    </svg>
  );
}

interface Props {
  req: LeaveRequest;
  heading?: ReactNode;
  stamp?: { label: string; tone: StampTone } | null;
  children?: ReactNode; // actions
}

/** A leave request drawn as a leave slip: who, when, the checks, who else is away. */
export function Slip({ req, heading, stamp, children }: Props) {
  const failed = req.checks.filter((c) => !c.ok).length;
  return (
    <article className={`slip${stamp ? " slip-decided" : ""}`} aria-label={`Leave request from ${req.employee}`}>
      {heading && <div className="slip-heading">{heading}</div>}
      <header className="slip-head">
        <div>
          <h3 className="slip-name">{req.employee}</h3>
          <p className="slip-role">{req.job_title}</p>
        </div>
        <div className="slip-type">
          <span className="slip-days">{formatDays(req.days)}</span>
          <span className="slip-kind">{req.leave_type}</span>
        </div>
      </header>
      <p className="slip-when">{formatRange(req.start_date, req.end_date)}</p>
      {req.reason && <p className="slip-reason">“{req.reason}”</p>}

      <ul className="slip-checks" aria-label={failed ? `${failed} check(s) failed` : "All checks pass"}>
        {req.checks.map((c) => (
          <li key={c.check} className={c.ok ? "" : "bad"}><Mark ok={c.ok} />{checkText(c, req)}</li>
        ))}
        <li className="overlap">
          {req.team_overlap.length === 0 ? "No one else in the team is away then." : `Also away: ${awayText(req.team_overlap)}.`}
        </li>
      </ul>
      {children && <div className="slip-actions">{children}</div>}
      {stamp && <div className={`stamp stamp-${stamp.tone}`} aria-hidden="true">{stamp.label}</div>}
    </article>
  );
}
