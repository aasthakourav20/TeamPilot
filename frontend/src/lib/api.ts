import { createSSEParser } from "./sse";
import type {
  Action, ChatEvent, Conversation, ConversationSummary, Doc, Health, LeaveRequest, Manager, ManagerInfo,
} from "./types";

/** Error from an API call, with the HTTP status. Status 0 means the server could not be reached at all. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/**
 * fetch() wrapper for JSON endpoints: returns the parsed body or throws ApiError.
 * On an error response, FastAPI's `detail` field becomes the message (a string, or a
 * list of validation errors joined with "; "); otherwise the HTTP status text is used.
 */
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError("Can't reach the TeamPilot server. Check that the API is running.", 0);
  }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch { /* not JSON */ }
    throw new ApiError(detail, res.status);
  }
  return res.json() as Promise<T>;
}

/** fetch() options for a POST with a JSON body. */
const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/**
 * Typed wrappers for the backend endpoints. Paths start with /api, which the Vite dev
 * server (vite.config.ts) or nginx in Docker (nginx.conf) forwards to the FastAPI backend.
 */
export const api = {
  health: () => request<Health>("/api/health"),
  managers: () => request<Manager[]>("/api/managers"),
  manager: (id: number) => request<ManagerInfo>(`/api/managers/${id}`),

  conversations: (managerId: number) => request<ConversationSummary[]>(`/api/conversations?manager_id=${managerId}`),
  conversation: (id: string, managerId: number) =>
    request<Conversation>(`/api/conversations/${id}?manager_id=${managerId}`),
  deleteConversation: (id: string, managerId: number) =>
    request<{ deleted: boolean }>(`/api/conversations/${id}?manager_id=${managerId}`, { method: "DELETE" }),

  approvals: (managerId: number) => request<LeaveRequest[]>(`/api/approvals?manager_id=${managerId}`),
  decide: (requestId: number, managerId: number, decision: Action["decision"], note?: string) =>
    request<{ new_status: string; employee: string }>(
      `/api/approvals/${requestId}/decision`, json({ manager_id: managerId, decision, note: note || null })),
  confirmAction: (actionId: string, managerId: number) =>
    request<{ new_status: string; employee: string }>(`/api/actions/${actionId}/confirm`, json({ manager_id: managerId })),
  dismissAction: (actionId: string, managerId: number) =>
    request<{ status: string }>(`/api/actions/${actionId}/dismiss`, json({ manager_id: managerId })),

  documents: () => request<Doc[]>("/api/documents"),
  document: (id: number) => request<Doc>(`/api/documents/${id}`),
  // Multipart form upload: no Content-Type header is set, so the browser adds the boundary itself.
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{ document: Doc; duplicate: boolean; queued: boolean }>("/api/documents", {
      method: "POST", body: form,
    });
  },
  reprocess: (id: number) => request<{ document: Doc }>(`/api/documents/${id}/reprocess`, { method: "POST" }),
  deleteDocument: (id: number) => request<{ deleted: boolean }>(`/api/documents/${id}`, { method: "DELETE" }),
  // Only builds a URL (no request). "#page=N" asks the browser's PDF viewer to open at that page.
  fileUrl: (id: number, page?: number | null) => `/api/documents/${id}/file${page ? `#page=${page}` : ""}`,
};

/** POST a question and receive agent events as they happen. */
export async function streamChat(
  body: { question: string; manager_id: number; conversation_id?: string | null },
  onEvent: (ev: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await fetch("/api/chat/stream", { ...json(body), signal });
  } catch (e) {
    // An abort (the Stop button) is not an error: end quietly.
    if ((e as Error).name === "AbortError") return;
    throw new ApiError("Can't reach the TeamPilot server. Check that the API is running.", 0);
  }
  if (!res.ok || !res.body) {
    const detail = await res.json().then((b) => b.detail, () => res.statusText);
    throw new ApiError(typeof detail === "string" ? detail : "The request was rejected.", res.status);
  }
  // Decode the byte stream to text and feed it to the SSE parser. Each message's event name
  // becomes `type` and its JSON data supplies the other ChatEvent fields.
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  const push = createSSEParser(({ event, data }) => {
    try {
      onEvent({ type: event, ...JSON.parse(data) } as ChatEvent);
    } catch { /* ignore a malformed frame */ }
  });
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      push(value);
    }
  } catch (e) {
    if ((e as Error).name !== "AbortError") throw e;
  }
}
