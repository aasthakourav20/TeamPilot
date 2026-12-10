// Shapes returned by the FastAPI backend.

/** A manager you can act as (picked in the header), with team size and number of pending requests. */
export interface Manager {
  id: number;
  full_name: string;
  job_title: string;
  department: string;
  team_size: number;
  pending: number;
}

/** A person on a manager's team. */
export interface TeamMember {
  id: number;
  full_name: string;
  job_title: string;
}

/** The selected manager's details and team (GET /api/managers/{id}). */
export interface ManagerInfo {
  id: number;
  full_name: string;
  job_title: string;
  department: string;
  team: TeamMember[];
}

/**
 * Service status from GET /api/health: database, language model (LLM) and Kafka (the queue
 * uploaded documents go through). `models` maps each required model name to whether it is available.
 */
export interface Health {
  database: boolean;
  llm: boolean;
  llm_provider?: string;
  kafka: boolean;
  models: Record<string, boolean>;
  ok?: boolean;
}

/** One policy check on a leave request (enough balance, within the consecutive-day limit), with the backend's explanation. */
export interface Check {
  check: "balance" | "max_consecutive_days" | string;
  ok: boolean;
  detail: string;
}

/**
 * Leave balance for one leave type and year. `carried_forward` is unused leave brought over
 * from last year. `remaining` is before pending requests are subtracted; `available` is after.
 */
export interface Balance {
  allotted: number;
  carried_forward: number;
  used: number;
  remaining: number;
  pending: number;
  available: number;
}

/** A teammate's leave that overlaps the dates of the request being reviewed. */
export interface Overlap {
  full_name: string;
  start_date: string;
  end_date: string;
  status: string;
}

/**
 * A leave request as shown on an approval slip, with its balance, policy checks and team overlaps.
 * Dates are ISO "YYYY-MM-DD" strings.
 */
export interface LeaveRequest {
  id: number;
  employee_id: number;
  employee: string;
  job_title: string;
  leave_type_code: string;
  leave_type: string;
  max_consecutive_days: number | null;
  start_date: string;
  end_date: string;
  days: number;
  reason: string | null;
  status: string;
  applied_at: string;
  balance: Balance | null;
  checks: Check[];
  team_overlap: Overlap[];
}

/**
 * Life of an assistant-proposed decision: "proposed" until the manager confirms or dismisses it.
 * The backend marks it "expired" if confirmation comes too late.
 */
export type ActionStatus = "proposed" | "confirmed" | "dismissed" | "expired";

/** An approve/reject decision the assistant prepared. Nothing changes until the manager confirms it. */
export interface Action {
  action_id: string;
  decision: "approve" | "reject";
  note: string | null;
  status: ActionStatus;
  request: LeaveRequest;
}

/**
 * A source passage behind an answer. `n` matches the [n] marker in the answer text;
 * `score` is the search ranking score.
 */
export interface Citation {
  n: number;
  document_id: number;
  title: string;
  filename: string;
  page: number | null;
  section: string | null;
  snippet: string;
  score: number;
}

/** Chart kinds the assistant can ask for. */
export type ChartType = "bar" | "line" | "pie";

/**
 * A chart to draw: `x` is the category column, `y` the value column(s), `data` the rows,
 * and `sql` the query that produced them.
 */
export interface ChartSpec {
  type: ChartType;
  title: string;
  x: string;
  y: string[];
  data: Record<string, string | number>[];
  sql: string;
}

/** The agent called a tool (for example run_sql) with these arguments. */
export interface ToolCallStep {
  type: "tool_call";
  name: string;
  args: Record<string, unknown>;
}

/** What a tool returned; `ok` is false when it failed, and the agent may then try again. */
export interface ToolResultStep {
  type: "tool_result";
  name: string;
  ok: boolean;
  data: Record<string, unknown>;
}

/** One entry in the "How I got this" trail under an answer. */
export type Step = ToolCallStep | ToolResultStep;

/** Extras saved with an assistant message: tool steps, charts, actions, citations, or an error. */
export interface Payload {
  steps: Step[];
  charts: ChartSpec[];
  actions: Action[];
  citations: Citation[];
  error?: string;
}

/** A saved conversation in the sidebar list; `messages` is how many messages it has. */
export interface ConversationSummary {
  id: string;
  title: string;
  updated_at: string;
  messages: number;
}

/** A message as saved by the backend; `payload` holds the assistant extras. */
export interface StoredMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  payload: Payload | null;
  created_at: string;
}

/** A full conversation with its messages (GET /api/conversations/{id}). */
export interface Conversation {
  id: string;
  title: string;
  messages: StoredMessage[];
}

/** Document pipeline: uploaded (waiting), processing, ready to search, or failed. */
export type DocStatus = "uploaded" | "processing" | "ready" | "failed";

/**
 * An uploaded document. While processing, `chunks_embedded` of `num_chunks` passages have been
 * embedded (turned into number vectors used for search). `source` is "upload" or "sample".
 */
export interface Doc {
  id: number;
  title: string;
  filename: string;
  mime_type: string | null;
  status: DocStatus;
  error: string | null;
  num_chunks: number | null;
  chunks_embedded: number;
  pages: number | null;
  size_bytes: number | null;
  source: string;
  uploaded_at: string;
  processed_at: string | null;
}

// Events on the chat stream (POST /api/chat/stream).
export type ChatEvent =
  | { type: "conversation"; id: string; title: string }
  | { type: "step"; step: number }
  | ToolCallStep
  | ToolResultStep
  | { type: "chart"; chart: ChartSpec }
  | { type: "action"; action: Action }
  | { type: "answer"; content: string; citations: Citation[] }
  | { type: "error"; message: string }
  | { type: "done" };

// Events on the live stream (GET /api/events).
export interface LiveEvent {
  channel: "hr_events" | "doc_events";
  event?: string;
  id: number;
  status?: string;
  approver_id?: number;
  chunks_embedded?: number;
  num_chunks?: number;
  error?: string;
}

// A chat message as the UI holds it (from a stored conversation or a live stream).
export interface UIMessage {
  key: string;
  role: "user" | "assistant";
  content: string;
  steps: Step[];
  charts: ChartSpec[];
  actions: Action[];
  citations: Citation[];
  error?: string;
  pending?: boolean;
  working?: string;
}
