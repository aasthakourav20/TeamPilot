import { memo, useState } from "react";
import { relativeTime } from "../lib/format";
import type { ConversationSummary } from "../lib/types";

interface Props {
  items: ConversationSummary[];
  activeId: string | null;
  onSelect: (id: string | null) => void;
  onDelete: (id: string) => void;
}

/** Sidebar list of saved conversations: start a new one, open one, or delete one after confirming. */
export const Conversations = memo(function Conversations({ items, activeId, onSelect, onDelete }: Props) {
  const [confirm, setConfirm] = useState<string | null>(null);
  return (
    <nav className="convs" aria-label="Conversations">
      <button className="btn btn-new" onClick={() => onSelect(null)}>New conversation</button>
      {items.length === 0 && <p className="convs-empty">Your conversations are saved here, so you can pick up where you left off.</p>}
      <ul>
        {items.map((c) => (
          <li key={c.id} className={c.id === activeId ? "active" : ""}>
            <button className="conv" aria-current={c.id === activeId ? "page" : undefined} onClick={() => onSelect(c.id)}>
              <span className="conv-title">{c.title}</span>
              <span className="conv-time">{relativeTime(c.updated_at)}</span>
            </button>
            {confirm === c.id ? (
              <span className="conv-confirm">
                <button className="link danger" onClick={() => { setConfirm(null); onDelete(c.id); }}>Delete</button>
                <button className="link" onClick={() => setConfirm(null)}>Keep</button>
              </span>
            ) : (
              <button className="conv-del" aria-label={`Delete “${c.title}”`} onClick={() => setConfirm(c.id)}>
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg>
              </button>
            )}
          </li>
        ))}
      </ul>
    </nav>
  );
});
