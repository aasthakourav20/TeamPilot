import { useCallback, useEffect, useRef, useState } from "react";
import { Approvals } from "./components/Approvals";
import { Chat } from "./components/Chat";
import { Conversations } from "./components/Conversations";
import { Documents } from "./components/Documents";
import { Header } from "./components/Header";
import { useToast } from "./components/Toast";
import { api } from "./lib/api";
import type { ConversationSummary, Doc, Health, LeaveRequest, LiveEvent, Manager, ManagerInfo } from "./lib/types";

/** Which section the user picked in the top nav. */
type View = "chat" | "approvals" | "documents";
/** localStorage key that remembers the chosen manager across page reloads. */
const SAVED_MANAGER = "teampilot.manager";

/** Debounce: run `fn` once, `ms` after the last call (collapses bursts of live events). */
function useDebounced(fn: () => void, ms: number) {
  const timer = useRef<number | undefined>(undefined);
  const latest = useRef(fn);
  latest.current = fn;
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => latest.current(), ms);
  }, [ms]);
}

/**
 * Root component. Holds the selected manager, approvals, documents and conversations;
 * lays out the chat, conversation list and approvals/documents panel; and listens to
 * /api/events so lists refresh when the generator or backend reports a change.
 */
export default function App() {
  const toast = useToast();
  const [managers, setManagers] = useState<Manager[]>([]);
  const [managerId, setManagerId] = useState<number | null>(() => Number(localStorage.getItem(SAVED_MANAGER)) || null);
  const [manager, setManager] = useState<ManagerInfo | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [approvals, setApprovals] = useState<{ items: LeaveRequest[] | null; error: string | null }>({ items: null, error: null });
  const [docs, setDocs] = useState<{ items: Doc[] | null; error: string | null }>({ items: null, error: null });
  const [convs, setConvs] = useState<ConversationSummary[]>([]);
  const [activeConv, setActiveConv] = useState<string | null>(null);
  const [view, setView] = useState<View>("chat");
  const [navOpen, setNavOpen] = useState(false);

  // ---- loaders -------------------------------------------------------------
  const loadManagers = useCallback(() => api.managers().then(setManagers, () => {}), []);
  const loadApprovals = useCallback(() => {
    if (!managerId) return;
    api.approvals(managerId).then(
      (items) => setApprovals({ items, error: null }),
      (e: Error) => setApprovals((s) => ({ items: s.items, error: e.message })),
    );
  }, [managerId]);
  const loadDocs = useCallback(() => {
    api.documents().then((items) => setDocs({ items, error: null }), (e: Error) => setDocs((s) => ({ ...s, error: e.message })));
  }, []);
  const loadConvs = useCallback(() => {
    if (managerId) api.conversations(managerId).then(setConvs, () => {});
  }, [managerId]);

  const refreshApprovals = useDebounced(() => { loadApprovals(); loadManagers(); }, 300);
  const refreshDocs = useDebounced(loadDocs, 300);

  // ---- startup -------------------------------------------------------------
  // Load managers once. Keep the saved manager if it still exists, else default to
  // the demo manager Karthik Reddy, else the first one.
  useEffect(() => {
    api.managers().then((ms) => {
      setManagers(ms);
      setManagerId((cur) => (cur && ms.some((m) => m.id === cur) ? cur
        : ms.find((m) => m.full_name === "Karthik Reddy")?.id ?? ms[0]?.id ?? null));
    }, (e: Error) => toast(e.message, "error"));
    loadDocs();
  }, [loadDocs, toast]);

  // Poll health every 20 s and when the tab becomes visible again; skip while hidden.
  // `stop` drops replies that arrive after unmount.
  useEffect(() => {
    let stop = false;
    const tick = () => { if (!document.hidden) api.health().then((h) => !stop && setHealth(h), () => !stop && setHealth(null)); };
    tick();
    const id = window.setInterval(tick, 20000);
    document.addEventListener("visibilitychange", tick);
    return () => { stop = true; window.clearInterval(id); document.removeEventListener("visibilitychange", tick); };
  }, []);

  // ---- per manager ---------------------------------------------------------
  // On manager change: remember the choice, clear the previous manager's data, load the new one's.
  useEffect(() => {
    if (!managerId) return;
    localStorage.setItem(SAVED_MANAGER, String(managerId));
    setManager(null);
    setApprovals({ items: null, error: null });
    setActiveConv(null);
    api.manager(managerId).then(setManager, () => {});
    loadApprovals();
    loadConvs();
  }, [managerId, loadApprovals, loadConvs]);

  // ---- live updates --------------------------------------------------------
  // Live updates over SSE. EventSource holds a GET connection open and reconnects on its own.
  // HR events only trigger a debounced reload of approvals. Document progress events patch
  // that document's progress bar in place; other document events reload the list.
  useEffect(() => {
    if (!managerId) return;
    const es = new EventSource(`/api/events?manager_id=${managerId}`);
    const onHr = () => refreshApprovals();
    const onDoc = (e: MessageEvent) => {
      const ev = JSON.parse(e.data) as LiveEvent;
      if (ev.status === "processing" && ev.num_chunks != null) {
        setDocs((s) => ({ ...s, items: s.items?.map((d) => d.id === ev.id
          ? { ...d, status: "processing", chunks_embedded: ev.chunks_embedded ?? 0, num_chunks: ev.num_chunks ?? null } : d) ?? null }));
      } else {
        refreshDocs();
      }
    };
    es.addEventListener("hr_events", onHr);
    es.addEventListener("doc_events", onDoc as EventListener);
    return () => es.close();
  }, [managerId, refreshApprovals, refreshDocs]);

  // ---- handlers ------------------------------------------------------------
  const onConversationStarted = useCallback((id: string) => { setActiveConv(id); loadConvs(); }, [loadConvs]);
  const onSelectConv = useCallback((id: string | null) => { setActiveConv(id); setNavOpen(false); setView("chat"); }, []);
  const onDeleteConv = useCallback((id: string) => {
    if (!managerId) return;
    api.deleteConversation(id, managerId).then(() => {
      setActiveConv((cur) => (cur === id ? null : cur));
      loadConvs();
    }, (e: Error) => toast(e.message, "error"));
  }, [managerId, loadConvs, toast]);
  const onDecided = useCallback(() => { loadApprovals(); loadManagers(); }, [loadApprovals, loadManagers]);

  const pending = approvals.items?.length ?? 0;
  const working = docs.items?.filter((d) => d.status === "uploaded" || d.status === "processing").length ?? 0;
  const tab = view === "chat" ? "approvals" : view;  // what the side panel shows on wide screens

  return (
    <div className="app">
      <Header managers={managers} managerId={managerId} onManager={setManagerId} health={health}
        onToggleNav={() => setNavOpen((o) => !o)} />

      <nav className="views" aria-label="Sections">
        {(["chat", "approvals", "documents"] as View[]).map((v) => (
          <button key={v} aria-pressed={view === v} onClick={() => setView(v)}>
            {v === "chat" ? "Chat" : v === "approvals" ? `Approvals${pending ? ` (${pending})` : ""}` : "Documents"}
          </button>
        ))}
      </nav>

      <div className="body" data-view={view}>
        <aside className={`rail${navOpen ? " open" : ""}`}>
          <Conversations items={convs} activeId={activeConv} onSelect={onSelectConv} onDelete={onDeleteConv} />
        </aside>
        {navOpen && <button className="scrim" aria-label="Close conversations" onClick={() => setNavOpen(false)} />}

        <main className="main">
          {managerId && (
            <Chat managerId={managerId} manager={manager} conversationId={activeConv}
              onConversationStarted={onConversationStarted} onTurnFinished={loadConvs} onActionResolved={onDecided} />
          )}
        </main>

        <aside className="side" aria-label="Approvals and documents">
          <div className="tabs" role="tablist">
            <button role="tab" aria-selected={tab === "approvals"} onClick={() => setView("approvals")}>
              Pending approvals {pending > 0 && <span className="count">{pending}</span>}
            </button>
            <button role="tab" aria-selected={tab === "documents"} onClick={() => setView("documents")}>
              Documents {working > 0 && <span className="count count-quiet">{working}</span>}
            </button>
          </div>
          <div className="side-body" role="tabpanel">
            {tab === "approvals" && managerId
              ? <Approvals managerId={managerId} items={approvals.items} error={approvals.error} onChanged={onDecided} onRetry={loadApprovals} />
              : <Documents docs={docs.items} error={docs.error} onChanged={loadDocs} />}
          </div>
        </aside>
      </div>
    </div>
  );
}
