import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";

type Tone = "ok" | "error";
/** Show a toast. "error" toasts stay 7 s, others 4 s. */
type Push = (message: string, tone?: Tone) => void;

/** Defaults to a no-op so a component outside ToastProvider doesn't crash. */
const ToastContext = createContext<Push>(() => {});

/**
 * Holds the visible toasts (at most 4) and renders them in an aria-live region,
 * so screen readers announce them.
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<{ id: number; message: string; tone: Tone }[]>([]);
  const next = useRef(0);
  const push = useCallback<Push>((message, tone = "ok") => {
    const id = next.current++;
    setItems((xs) => [...xs.slice(-3), { id, message, tone }]);
    window.setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), tone === "error" ? 7000 : 4000);
  }, []);
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {items.map((t) => <div key={t.id} className={`toast toast-${t.tone}`}>{t.message}</div>)}
      </div>
    </ToastContext.Provider>
  );
}

/** Get the toast function: toast("Saved") or toast(message, "error"). */
export const useToast = () => useContext(ToastContext);
