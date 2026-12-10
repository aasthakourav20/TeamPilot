import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, streamChat } from "../lib/api";
import { firstName } from "../lib/format";
import type { ChatEvent, ManagerInfo, StoredMessage, UIMessage } from "../lib/types";
import { AssistantMessage } from "./AssistantMessage";
import { TOOL_WORKING } from "./Steps";

interface Props {
  managerId: number;
  manager: ManagerInfo | null;
  conversationId: string | null;
  onConversationStarted: (id: string) => void;
  onTurnFinished: () => void;
  onActionResolved: () => void;
}

/** Unique React keys for messages created in this session: "m1", "m2", ... */
let seq = 0;
const key = () => `m${++seq}`;

/** Convert a saved message to the shape the UI renders. A turn that failed shows its error instead of its text. */
function fromStored(m: StoredMessage): UIMessage {
  const p = m.payload;
  return {
    key: `s${m.id}`, role: m.role,
    content: p?.error ? "" : m.content,
    error: p?.error,
    steps: p?.steps ?? [], charts: p?.charts ?? [], actions: p?.actions ?? [], citations: p?.citations ?? [],
  };
}

/**
 * Starter questions for an empty chat. The Rahul policy question (a seeded demo case)
 * is offered only when Rahul Sharma is on this manager's team.
 */
function suggestions(manager: ManagerInfo | null): string[] {
  const out = [
    "Which leave requests are pending my approval?",
    "Who was absent in my team this week?",
    "Show leave taken per department this month as a chart.",
    "How many sick leaves do employees get per year?",
  ];
  if (manager?.team.some((p) => p.full_name === "Rahul Sharma")) {
    out.push("Rahul has asked for 6 days of casual leave. Does that follow policy, and does he have enough balance?");
  } else {
    out.push("What's the notice period for resignation?");
  }
  return out;
}

/** "Good morning", "Good afternoon" or "Good evening" by the browser's local hour. */
function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/**
 * The chat panel: opens a saved conversation, sends questions, and streams each answer
 * into a placeholder assistant message as events arrive.
 */
export function Chat({ managerId, manager, conversationId, onConversationStarted, onTurnFinished, onActionResolved }: Props) {
  const [messages, setMessages] = useState<UIMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const streamedConv = useRef<string | null>(null);  // the conversation this view just created
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const textarea = useRef<HTMLTextAreaElement>(null);

  // Load a conversation picked from the list (not the one we are streaming into).
  useEffect(() => {
    if (conversationId === streamedConv.current && conversationId !== null) return;
    abort.current?.abort();
    streamedConv.current = conversationId;
    setLoadError(null);
    if (!conversationId) {
      setMessages([]);
      return;
    }
    let live = true;
    api.conversation(conversationId, managerId).then(
      (c) => { if (live) { setMessages(c.messages.map(fromStored)); stick.current = true; } },
      (e: Error) => { if (live) setLoadError(e.message); },
    );
    return () => { live = false; };
  }, [conversationId, managerId]);

  // Keep the newest message in view, unless the user has scrolled up to read (`stick` is false).
  // useLayoutEffect runs before paint, so the jump is not visible.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [messages]);

  // Send a question: append the user message and an empty "pending" assistant message,
  // then fill that placeholder from the stream.
  const send = useCallback(async (raw: string) => {
    const question = raw.trim();
    if (!question || busy) return;
    const aKey = key();
    setMessages((ms) => [
      ...ms,
      { key: key(), role: "user", content: question, steps: [], charts: [], actions: [], citations: [] },
      { key: aKey, role: "assistant", content: "", steps: [], charts: [], actions: [], citations: [], pending: true },
    ]);
    setInput("");
    setBusy(true);
    stick.current = true;
    const update = (fn: (m: UIMessage) => UIMessage) =>
      setMessages((ms) => ms.map((m) => (m.key === aKey ? fn(m) : m)));
    const ctrl = new AbortController();
    abort.current = ctrl;

    // Every stream event updates only the placeholder message (matched by aKey).
    const onEvent = (ev: ChatEvent) => {
      switch (ev.type) {
        // The backend started a new conversation. Record it first so the load effect above
        // sees it as ours and does not reload it mid-stream.
        case "conversation":
          if (streamedConv.current !== ev.id) {
            streamedConv.current = ev.id;
            onConversationStarted(ev.id);
          }
          break;
        case "step":
          update((m) => ({ ...m, working: m.steps.length ? "Reading the results…" : "Thinking…" }));
          break;
        case "tool_call":
          update((m) => ({ ...m, steps: [...m.steps, ev], working: TOOL_WORKING[ev.name] ?? "Working…" }));
          break;
        case "tool_result":
          update((m) => ({ ...m, steps: [...m.steps, ev] }));
          break;
        case "chart":
          update((m) => ({ ...m, charts: [...m.charts, ev.chart] }));
          break;
        case "action":
          update((m) => ({ ...m, actions: [...m.actions, ev.action] }));
          break;
        case "answer":
          update((m) => ({ ...m, content: ev.content, citations: ev.citations }));
          break;
        case "error":
          update((m) => ({ ...m, error: ev.message }));
          break;
      }
    };

    try {
      await streamChat({ question, manager_id: managerId, conversation_id: streamedConv.current }, onEvent, ctrl.signal);
      if (ctrl.signal.aborted) update((m) => ({ ...m, error: m.content ? undefined : "Stopped." }));
    } catch (e) {
      update((m) => ({ ...m, error: (e as Error).message }));
    } finally {
      update((m) => ({ ...m, pending: false, working: undefined }));
      setBusy(false);
      abort.current = null;
      onTurnFinished();
      textarea.current?.focus();
    }
  }, [busy, managerId, onConversationStarted, onTurnFinished]);

  // Stop any running stream when the chat unmounts.
  useEffect(() => () => abort.current?.abort(), []);

  // Grow the textarea with its content, up to ~6 lines.
  useLayoutEffect(() => {
    const el = textarea.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [input]);

  const empty = messages.length === 0 && !loadError;

  return (
    <section className="chat" aria-label="Chat">
      <div className="chat-scroll" ref={scroller}
        onScroll={(e) => {
          // Count as "stuck to the bottom" when within 80px of it.
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}>
        <div className="chat-inner">
          {loadError && <p className="panel-msg">Couldn't open this conversation: {loadError}</p>}
          {empty && (
            <div className="welcome">
              <h1>{greeting()}{manager ? `, ${firstName(manager.full_name)}` : ""}.</h1>
              <p>
                Ask about your team's leave, attendance and balances, or about company policy.
                Answers from documents come with sources, and approvals wait for your confirmation.
              </p>
              <ul className="suggestions">
                {suggestions(manager).map((s) => (
                  <li key={s}><button onClick={() => send(s)} disabled={busy}>{s}</button></li>
                ))}
              </ul>
            </div>
          )}
          {messages.map((m) => m.role === "user"
            ? <div key={m.key} className="msg msg-user"><p>{m.content}</p></div>
            : <AssistantMessage key={m.key} msg={m} managerId={managerId} onActionResolved={onActionResolved} />)}
        </div>
      </div>

      <form className="composer" onSubmit={(e) => { e.preventDefault(); send(input); }}>
        <label htmlFor="question" className="sr-only">Your question</label>
        <textarea
          id="question" ref={textarea} rows={1} value={input} maxLength={2000}
          placeholder="Ask about your team, leave or company policy"
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            // Enter sends, Shift+Enter adds a line. isComposing skips the Enter that confirms
            // IME input (for example, typing Hindi with an input method).
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send(input);
            }
          }}
        />
        {busy
          ? <button type="button" className="btn btn-quiet" onClick={() => abort.current?.abort()}>Stop</button>
          : <button type="submit" className="btn btn-primary" disabled={!input.trim()}>Ask</button>}
      </form>
    </section>
  );
}
