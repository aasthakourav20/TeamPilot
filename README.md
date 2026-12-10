# TeamPilot

An HR assistant for people managers. Ask in plain English. It answers from the live HR
database (by writing SQL) and from company documents (with citations), and it prepares leave
approvals that the manager confirms with a button. The same tools are available to Claude
Desktop and Cursor over MCP.

![TeamPilot answering "Show leave taken per department this month as a chart" with a bar chart, next to the Pending approvals panel](assets/teampilot-chat.png)

*Asked for leave per department as a chart, the agent writes the SQL, draws the chart and
summarises it. The Pending approvals panel shows each request's balance check, the
consecutive-days limit and who else is away.*

| # | Stage | State |
|---|-------|-------|
| 1 | Data generator → PostgreSQL | ✅ |
| 2 | Agent backend (FastAPI, SQL tools, RAG tool, charts, approvals) | ✅ |
| 2b | RAG pipeline (upload → Kafka → worker → pgvector) | ✅ |
| 3 | React UI | ✅ |
| 4 | Conversation memory, "my team" scoping, live updates, error handling | ✅ |
| 5 | MCP server | ✅ |

```
HR data generator ─────────────────────────────► PostgreSQL (HR tables, pg_notify)
                                                     ▲   ▲
React UI (nginx) ◄──► FastAPI agent ◄──► LLM API ────┘   │ read-only SQL (hr_readonly)
   ▲  SSE: chat + live events   │  Gemini/OpenAI/Ollama  │ hybrid search (pgvector + full text)
   │                            │ upload                 │
   │                            ▼                        │
   │              Kafka "document-uploaded" ──► worker: parse → chunk → embed ──┘
   │
MCP server (stdio / HTTP) ──► same tools ──► Claude Desktop, Cursor
```

## Quick start

```bash
cp .env.example .env                    # then set LLM_API_KEY (see run.md for getting one)
docker compose up -d --build
```

Then open **http://localhost:3000**. You're signed in as Karthik Reddy, an engineering
manager whose team has the demo requests. Other useful addresses:

- `curl localhost:8000/api/health` should show database, `llm`, both models and Kafka as true.
- [run.md](run.md) has the full guide: API keys, dev mode, switching providers, troubleshooting.
- http://localhost:8000/docs has the API reference.
- `python3 backend/scripts/try_questions.py` runs the example questions and prints every tool
  call, which is useful for seeing how the 3B model behaves.

| Service | Port | What it does |
|---|---|---|
| `web` | 3000 | React UI; nginx also proxies `/api` (including both event streams) |
| `api` | 8000 | FastAPI: chat, conversations, approvals, documents, live events |
| `worker` | | Kafka consumer that indexes uploaded documents |
| `docs-seed` | | One-shot: queues the sample documents in `docs/` |
| `generator` | | Seeds 3 months of HR history, then adds live activity every 5 s |
| `mcp` | 8001 | MCP server over streamable HTTP |
| `postgres` | 5432 | PostgreSQL 16 + pgvector |
| `kafka` | 29092 | Kafka in KRaft mode |
| `ollama` | 11434 | Optional, `--profile local-llm` with `LLM_PROVIDER=ollama`: `qwen2.5:3b` (chat) and `nomic-embed-text` (embeddings) |

## Try these (as Karthik Reddy)

| Question | What happens |
|---|---|
| Which leave requests are pending my approval? | SQL, shown under "How I got this"; Priya (3 days earned leave) and Rahul (6 days casual leave) |
| Who was absent in my team this week? | SQL scoped with `reports_of()` |
| Show leave taken per department this month as a chart. | `make_chart` → bar chart, with the numbers available as a table |
| How many sick leaves do employees get per year? | Document search → 12 days, with a citation to the Leave Policy page |
| What's the notice period for resignation? | 60 days, or 90 for managers and above, from the HR Handbook |
| Rahul has asked for 6 days of casual leave. Does that follow policy, and does he have enough balance? | Both sources: casual leave is capped at 3 days in a row, and he has 4 days left |
| Reject his leave | Uses the conversation's memory of Rahul's request and prepares a rejection; nothing changes until **Confirm rejection** |
| Approve Priya's leave. | Prepares the approval; **Confirm approval** applies it |

The **Pending approvals** panel updates live as the generator creates requests. Each request
is a slip with its balance and consecutive-days checks and who else is away. Approve or
reject there directly. The **Documents** tab takes PDF, TXT and Markdown uploads (25 MB max)
and shows each one go from waiting to processing (with progress) to ready.

## Using it from Claude Desktop or Cursor (MCP)

`backend/mcp_server.py` exposes the same tools, with the same read-only SQL role and the same
approval checks:

| Tool | |
|---|---|
| `who_am_i` | signed-in manager, team, today's date |
| `run_sql` | one read-only SELECT (schema is in the server instructions and the `teampilot://schema` resource) |
| `search_documents` | passages with title, section and page |
| `make_chart` | chart-ready data from a SELECT |
| `list_pending_approvals`, `get_leave_request` | requests with balance/policy checks and team overlap |
| `propose_leave_decision` | prepares approve/reject and returns an `action_id`; changes nothing |
| `confirm_leave_decision` | applies it; marked destructive, so clients ask you first |
| `cancel_leave_decision`, `list_documents` | |

There's also a prompt, **Review my pending approvals**. The signed-in manager is set with
`MCP_MANAGER` (a name or employee id) when the server starts. Tools never take a manager
argument, so a model can't act as someone else.

**Cursor** (`.cursor/mcp.json`), using the `mcp` service from Compose:

```json
{ "mcpServers": { "teampilot": { "url": "http://localhost:8001/mcp" } } }
```

**Claude Desktop** (`claude_desktop_config.json`) runs it over stdio inside Docker:

```json
{
  "mcpServers": {
    "teampilot": {
      "command": "docker",
      "args": ["compose", "-f", "/home/aastha/Desktop/AI Project/teampilot/docker-compose.yml",
               "run", "--rm", "-T", "-e", "MCP_MANAGER=Karthik Reddy", "mcp", "python", "mcp_server.py"]
    }
  }
}
```

Without Docker, point `command` at a Python that has `backend/requirements.txt` installed, set
`args` to `["/path/to/teampilot/backend/mcp_server.py"]`, and pass `DATABASE_URL`,
`READONLY_DATABASE_URL`, `OLLAMA_URL` and `MCP_MANAGER` in `env`, with `localhost` hosts.

## How it works

### Data (stage 1)

| Table | What's in it |
|---|---|
| `departments` | 6 departments, each with a `head_id` |
| `employees` | 80 people; `manager_id` forms the org chart (the CEO has none) |
| `leave_types` | CL, SL, EL, ML, PL, LOP with quotas and limits |
| `leave_balances` | per employee × type × year: `allotted`, `carried_forward`, `used` |
| `leave_requests` | `pending` / `approved` / `rejected` / `cancelled`, with `approver_id` |
| `attendance` | one row per employee per working day: `present`, `wfh`, `absent`, `on_leave`, `half_day` |
| `holidays` | company holidays 2026–2027 |
| `leave_balance_summary` (view) | `remaining` (before pending requests) and `available` (after) |
| `reports_of(manager, direct_only)` | function: a manager's direct reports, or the whole org below them |
| `documents`, `document_chunks` | RAG store: `vector(768)` with HNSW, plus a full-text index |
| `pending_actions` | approve/reject proposals waiting for the manager to confirm |
| `conversations`, `conversation_messages` | saved chats, with tool facts and the UI payload |

Leave `days` are working days (weekends and holidays excluded); `used` goes up on approval.

The **generator** seeds once (deterministic for a given `SEED`) and then runs live:
- **Org:** the CEO, 6 department heads and team leads, 13 managers in all.
- **History:** about 90 days of leave and attendance, plus about 30 pending requests. Some
  break the 3-day casual-leave rule or overreach the balance, so managers have something to catch.
- **Live activity:** check-ins from 08:30 IST and check-outs from 17:30, new requests,
  cancellations, auto-cancellation of stale requests, back-filling after downtime, and a
  year-end carry-forward. Every change is sent as `pg_notify('hr_events', …)`.

Demo anchors: Karthik Reddy manages Rahul Sharma, who has a pending 6-day casual leave
request and only 4 days left, and Priya Nair, who has a pending 3-day earned leave request
within her balance. Re-seed with
`docker compose run --rm generator python main.py --reset --seed-only`.

The sample Leave Policy (`docs/source/leave_policy.md`) and `generator/reference.py` share
these numbers. Change both together:

| Type | Per year | Rules |
|---|---|---|
| Casual (CL) | 12 | max 3 consecutive working days; half days; lapses at year end |
| Sick (SL) | 12 | certificate beyond 2 days; no carry forward |
| Earned (EL) | 18 | apply ≥ 7 days ahead; max 15 days at a time; carry forward up to 15 |
| Maternity (ML) | 182 days | |
| Paternity (PL) | 5 | within 3 months of birth |
| Without pay (LOP) | | only when paid leave runs out |

### The agent (stage 2)

A tool-calling loop around the chat model (`CHAT_MODEL`: a hosted model through any OpenAI-compatible API, or `qwen2.5:3b` on local Ollama) with five tools: `run_sql`, `search_documents`,
`make_chart`, `get_leave_request`, `propose_leave_decision`.

- **SQL safety:** a sqlglot check comes first: one statement, SELECT/WITH only, no DML
  anywhere (including CTEs), no `pg_sleep`, `set_config` or file functions, and no
  `FOR UPDATE`. The query then runs as `hr_readonly` in a read-only transaction with a 5 s
  timeout and an outer `LIMIT` (200 rows to the UI, 40 to the model). Errors come back with
  the real column names, so the model fixes its own query.
- **Small-model handling:** the schema and the manager's team are in the system prompt.
  Tool calls written as text are still executed, repeated identical calls are
  short-circuited, and after 8 steps the model must answer.
- **Human in the loop:** the agent can only *propose*. Approving updates the request, the
  balance and any attendance already recorded, and the manager's click is what makes it
  happen.

### Documents (stage 2b)

An upload saves the file and a row (`uploaded`), publishes to Kafka and returns 202 at
once. The worker then claims the document (`processing`) and indexes it:
- **Parse:** PDF via pdfplumber. Table rows are kept whole with their headers, headings
  are found by font size, and repeated headers and footers are dropped. Markdown and text
  headings become sections.
- **Chunk:** about 900 characters, never crossing a section.
- **Embed:** `EMBED_MODEL` (hosted vectors are cut to their first 768 values and rescaled; locally `nomic-embed-text`), then store and mark `ready`.

Search fuses pgvector similarity with Postgres full-text search (RRF).

Reliability:
- Uploads are de-duplicated by SHA-256.
- Claiming is atomic, so duplicate Kafka events are harmless.
- A sweeper picks up anything Kafka lost or a crashed worker left behind.
- The worker waits for the embedding model before taking events.
- Status and progress go out as `pg_notify('doc_events', …)`.

### UI (stage 3)

React + TypeScript + Recharts (Vite), served by nginx. The page is a conversations rail, the
chat, and a side panel with pending approvals and documents. Narrow screens get a single
column with Chat / Approvals / Documents switches.
- **Chat:** answers stream in, and "How I got this" shows each step, the SQL and a preview
  of the rows. Citations are numbered links to the source page. Charts load lazily (Recharts
  is a separate chunk), and the app's own code is about 12 KB gzipped.
- **Live updates:** they come from `GET /api/events`, a server-sent event stream with one
  shared Postgres `LISTEN`, so approvals and document status update without polling.

### Memory, scoping, errors (stage 4)

- **Conversations:** saved per manager. Each turn feeds the last 3 turns back to the
  model, plus a compact "facts" summary of recent tool results, so a follow-up like
  "reject his leave" knows which request. Reopening a conversation shows proposals in
  their current state.
- **Scoping:** "My team" is `reports_of(id)` and "my org" is `reports_of(id, false)`.
  Approvals and conversations are limited to the signed-in manager.
- **Errors:**
  - Domain errors map to 404 or 409.
  - Database outages return 503.
  - Anything unexpected returns a 500 with a request id, which matches the `X-Request-ID`
    header and the server log line.
  - The chat stream always ends cleanly with an error event.
  - The UI shows a banner when the database, model or Kafka is down.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/health` | database, model provider (`llm`) + models, Kafka (cached 5 s) |
| GET | `/api/managers`, `/api/managers/{id}` | managers for the picker, a manager's team |
| POST | `/api/chat` | `{question, manager_id, conversation_id?}` → answer, citations, steps, charts, actions |
| POST | `/api/chat/stream` | same as SSE: `conversation`, `step`, `tool_call`, `tool_result`, `chart`, `action`, `answer`, `error`, `done` |
| GET / DELETE | `/api/conversations?manager_id=`, `/api/conversations/{id}?manager_id=` | list, open, delete |
| GET | `/api/approvals?manager_id=` | pending requests with checks and team overlap |
| POST | `/api/approvals/{id}/decision` | `{manager_id, decision, note?}` |
| POST | `/api/actions/{id}/confirm`, `/dismiss` | apply or drop an agent proposal |
| GET | `/api/events?manager_id=` | SSE: `hr_events` for this manager, `doc_events` for everyone |
| POST | `/api/documents` | multipart `file` → 202 `{document, duplicate, queued}` |
| GET | `/api/documents`, `/{id}`, `/{id}/chunks`, `/{id}/file` | list, one, its chunks, the original file |
| POST / DELETE | `/api/documents/{id}/reprocess`, `/api/documents/{id}` | re-index, delete |

## Development

```bash
# backend (API on :8000; needs Postgres, a model provider and Kafka; see run.md for the env)
cd backend && pip install -r requirements.txt
DATABASE_URL=postgresql://teampilot:teampilot@localhost:5432/teampilot \
READONLY_DATABASE_URL=postgresql://hr_readonly:readonly_pw@localhost:5432/teampilot \
KAFKA_BOOTSTRAP=localhost:29092 uvicorn app.main:app --reload

# frontend (Vite on :5173, proxies /api to :8000)
cd frontend && npm install && npm run dev
```

### Tests

```bash
cd backend && pip install -r requirements.txt pytest reportlab
DATABASE_URL=... READONLY_DATABASE_URL=... pytest -q      # 83 tests
cd frontend && npm test                                   # 7 tests; npm run typecheck
```

**The backend tests re-seed the database and delete documents and conversations**, so
point them at a development database. They need Postgres only. The model is replaced by a
scripted stand-in, embeddings by a hashed bag of words, and Kafka by librdkafka's built-in
mock broker. They cover:
- the SQL guard, every tool and the approval flow
- the API, including JSON, SSE, errors and live events
- conversation memory
- parsing and chunking of the sample documents, and retrieval of the right passage for six
  questions
- an end-to-end Kafka run through the real worker
- the MCP server in-process and over its real stdio and HTTP transports

`backend/scripts/try_questions.py` is the check with the real models.

## Layout

```
teampilot/
├── docker-compose.yml        # postgres, kafka, ollama (optional profile), generator, api, worker, docs-seed, mcp, web
├── db/init/                  # schema + read-only role (first start only)
├── generator/                # HR data: reference.py (org, leave rules), seed.py, live.py
├── backend/
│   ├── app/
│   │   ├── main.py           # routes, error handling, SSE
│   │   ├── agent.py          # tool-calling loop and system prompt
│   │   ├── chat.py           # conversation memory
│   │   ├── tools.py          # the five agent tools
│   │   ├── leave.py          # checks, propose/confirm, decisions
│   │   ├── events.py         # LISTEN → SSE fan-out
│   │   ├── migrations.py     # idempotent schema additions (run at startup)
│   │   ├── llm.py, db.py, config.py
│   │   ├── text_to_sql/      # SQL app: schema.py (prompt schema), sql_tool.py (validate + read-only run)
│   │   └── rag/              # RAG app: documents.py, kafka_bus.py, parsing.py, chunking.py,
│   │                         #   ingest.py, retrieval.py (embeddings + hybrid search), seed_docs.py
│   ├── worker.py             # Kafka RAG worker
│   ├── mcp_server.py         # MCP server (stdio / streamable HTTP)
│   ├── scripts/try_questions.py
│   └── tests/
├── frontend/                 # React + TS + Recharts; nginx.conf; Dockerfile
└── docs/                     # sample documents (+ source/ and build_pdfs.py)
```
