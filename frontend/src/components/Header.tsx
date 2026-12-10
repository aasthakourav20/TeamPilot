import { memo, useMemo } from "react";
import type { Health, Manager } from "../lib/types";

interface Props {
  managers: Manager[];
  managerId: number | null;
  onManager: (id: number) => void;
  health: Health | null;
  onToggleNav: () => void;
}

/** Plain-language warnings for the banner, one per unhealthy service. Empty until health is known. */
function problems(h: Health | null): string[] {
  if (!h) return [];
  const out: string[] = [];
  if (!h.database) out.push("The HR database isn't reachable, so answers about your team will fail.");
  if (!h.llm)
    out.push(h.llm_provider === "ollama"
      ? "The language model service (Ollama) isn't running. Start it to ask questions."
      : "No model API key is configured. Set LLM_API_KEY in .env and restart to ask questions.");
  else {
    const missing = Object.entries(h.models).filter(([, ok]) => !ok).map(([m]) => m);
    if (missing.length) out.push(`Ollama is still missing ${missing.join(" and ")}. It may still be downloading.`);
  }
  if (!h.kafka) out.push("Kafka isn't reachable. Uploads are saved and will be processed once it's back.");
  return out;
}

/**
 * Top bar: brand, the "Signed in as" manager picker grouped by department,
 * service status dots, and a warning banner when something is down.
 */
export const Header = memo(function Header({ managers, managerId, onManager, health, onToggleNav }: Props) {
  const byDept = useMemo(() => {
    const m = new Map<string, Manager[]>();
    for (const x of managers) m.set(x.department, [...(m.get(x.department) ?? []), x]);
    return [...m.entries()];
  }, [managers]);
  const issues = problems(health);
  const dot = (ok: boolean | undefined, label: string) => (
    <span className={`svc ${ok ? "svc-ok" : health ? "svc-bad" : ""}`} title={`${label}: ${ok ? "available" : "unavailable"}`}>
      {label}
    </span>
  );

  return (
    <>
      <header className="top">
        <button className="nav-toggle" aria-label="Show conversations" onClick={onToggleNav}>
          <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3 5h14M3 10h14M3 15h14" /></svg>
        </button>
        <a className="brand" href="/" aria-label="TeamPilot home">
          <svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" /><path d="M9 10h14M16 10v13" /></svg>
          TeamPilot
        </a>
        <label className="who">
          <span>Signed in as</span>
          <select value={managerId ?? ""} onChange={(e) => onManager(Number(e.target.value))} disabled={!managers.length}>
            {byDept.map(([dept, ms]) => (
              <optgroup key={dept} label={dept}>
                {ms.map((m) => (
                  <option key={m.id} value={m.id} title={m.job_title}>{m.full_name}{m.pending ? `, ${m.pending} pending` : ""}</option>
                ))}
              </optgroup>
            ))}
          </select>
        </label>
        <div className="services" aria-label="Service status">
          {dot(health?.database, "Database")}
          {dot(health?.llm && Object.values(health.models).every(Boolean), "Model")}
          {dot(health?.kafka, "Kafka")}
        </div>
      </header>
      {issues.length > 0 && (
        <div className="banner" role="status">{issues.map((t) => <p key={t}>{t}</p>)}</div>
      )}
    </>
  );
});
