# Running TeamPilot

TeamPilot needs two kinds of AI model:

| Model | Used for | Default |
|---|---|---|
| **Chat model** | Understanding questions, writing SQL, choosing tools, answering | `gemini-3.5-flash-lite` |
| **Embedding model** | Turning document text into vectors for search | `gemini-embedding-001` |

By default both run on **Google's servers** through the Gemini API, so nothing heavy runs on
your laptop. Your machine runs only Postgres, Kafka and the app itself.

Any API that speaks the OpenAI format works: Gemini, OpenAI, OpenRouter, Ollama Cloud. You
switch between them with settings in `.env`, no code changes.

---

## 1. Get an API key

### Recommended: Google Gemini (free tier, one key does both models)

1. Open https://aistudio.google.com/apikey and sign in with a Google account.
2. Accept the terms if asked, then click **Create API key**. If asked, let it create a
   Google Cloud project for you.
3. Copy the key. Treat it like a password: don't commit it, paste it in chat, or put it in code.

The free tier needs no billing, but it allows only a few requests per minute and per day.
Google changes the limits often; see the rate-limits page in AI Studio. One question here
makes 2 to 8 model calls, so on the free tier wait a moment between questions. If you hit
limits, add billing in AI Studio (Tier 1 needs a $5 prepayment); the code stays the same.

**Data:** check the Gemini API terms before sending real data. Free-tier prompts may be used
by Google to improve its products. TeamPilot's HR data is generated, so that's fine for the
demo, but not for real employee data.

### Alternative: OpenAI (paid, very reliable tool calling)

1. Sign in at https://platform.openai.com and add credit under **Settings → Billing**.
2. Go to **API keys → Create new secret key**, then copy it. It's shown only once.
3. In `.env`, use these values instead of the Gemini ones:
   ```
   LLM_BASE_URL=https://api.openai.com/v1
   CHAT_MODEL=gpt-6-luna
   EMBED_MODEL=text-embedding-3-small
   ```
   Prices on 2026-12-09: `gpt-6-luna` costs $0.10 per 1M input tokens and $0.50 per 1M output
   tokens, and is listed with function calling. `text-embedding-3-small` costs $0.02 per 1M
   tokens. A question uses a few model calls of a few thousand tokens each, so expect well
   under one cent per question.

Model names change often. If the provider says a model isn't found, pick a current one from
https://ai.google.dev/gemini-api/docs/models or https://platform.openai.com/docs/models.

---

## 2. Put the key in `.env`

```bash
cd "/home/aastha/Desktop/AI Project/teampilot"
cp .env.example .env              # first time only
```

Open `.env` in the editor and fill in `LLM_API_KEY=` with your key. Nothing else needs to
change for Gemini. `.env` is in `.gitignore`, so it won't be committed.

How the key reaches the code: `.env` → Docker Compose reads it → passes `LLM_API_KEY` into
the `api`, `worker`, `docs-seed` and `mcp` containers → `backend/app/config.py` reads it →
`backend/app/llm.py` sends it as `Authorization: Bearer …` on each request.

**Optional: test the key before starting.** This reads the key without showing it on screen:

```bash
read -rsp "API key: " LLM_API_KEY; echo
curl -s https://generativelanguage.googleapis.com/v1beta/openai/chat/completions \
  -H "Authorization: Bearer $LLM_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"gemini-3.5-flash-lite","messages":[{"role":"user","content":"Say hi"}]}'
unset LLM_API_KEY
```

A JSON reply with `"choices"` means the key and model work. A 401 or 403 means a bad key. A
404 or "model not found" means the model name has changed (see the models links above).

---

## 3a. Run everything in Docker

```bash
cd "/home/aastha/Desktop/AI Project/teampilot"
docker compose up -d --build          # builds and starts 8 services (no local model)
docker compose ps                     # docs-seed shows "exited (0)": it runs once
curl localhost:8000/api/health        # "llm": true, "llm_provider": "openai", database and kafka true
```

Open:
- UI: http://localhost:3000 (signed in as Karthik Reddy)
- API reference: http://localhost:8000/docs
- MCP (Cursor): http://localhost:8001/mcp

If you change `.env` later, run `docker compose up -d` again to apply it.

## 3b. Dev mode (you run the API and UI; code changes reload automatically)

**Terminal 0: start the infrastructure in Docker**
```bash
cd "/home/aastha/Desktop/AI Project/teampilot"
docker compose stop api worker web mcp docs-seed      # only if 3a was running
docker compose up -d postgres kafka generator
```

**Install the backend once**
```bash
cd "/home/aastha/Desktop/AI Project/teampilot/backend"
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**In every backend terminal: load `.env`, then set the database URLs** (these are the
`.env.example` defaults; change them if you changed the passwords)
```bash
cd "/home/aastha/Desktop/AI Project/teampilot/backend"
source .venv/bin/activate
set -a; . ../.env; set +a
export DATABASE_URL=postgresql://teampilot:teampilot@localhost:5432/teampilot
export READONLY_DATABASE_URL=postgresql://hr_readonly:readonly_pw@localhost:5432/teampilot
```

| Terminal | Command | What it is |
|---|---|---|
| 1 | `uvicorn app.main:app --reload --port 8000` | API; restarts when you save a `.py` file |
| 2 | `python worker.py` | Kafka consumer that indexes uploaded documents |
| 3 | `python -m app.rag.seed_docs ../docs` | One-shot: queues the sample documents |

Run the API and the worker from `backend/` so they share the `./uploads` folder. Don't pair a
local API with the Docker `worker`: they would look in different upload folders.

**Terminal 4: the UI**
```bash
cd "/home/aastha/Desktop/AI Project/teampilot/frontend"
npm install          # first time only
npm run dev          # http://localhost:5173, sends /api to localhost:8000
```

---

## Switching models or providers

- **Chat model only:** change `CHAT_MODEL` in `.env`, then run `docker compose up -d`.
- **Embedding model:** vectors from different models can't be compared, so re-index the
  documents after changing `EMBED_MODEL`:
  ```bash
  docker compose up -d
  curl -s localhost:8000/api/documents | python3 -c "import json,sys; [print(d['id']) for d in json.load(sys.stdin)]" \
    | xargs -I{} curl -s -X POST localhost:8000/api/documents/{}/reprocess -o /dev/null
  ```
- **Back to local Ollama** (needs about 3 GB of RAM; slow without an NVIDIA GPU): set
  `LLM_PROVIDER=ollama`, `CHAT_MODEL=qwen2.5:3b` and `EMBED_MODEL=nomic-embed-text` in `.env`,
  then run `docker compose --profile local-llm up -d`, and re-index the documents as above.

---

## Everyday commands

| Goal | Command |
|---|---|
| Logs for one service | `docker compose logs -f api` (or `worker`, `generator`) |
| Stop everything, keep data | `docker compose down` |
| Start again | `docker compose up -d` |
| Rebuild after code changes (3a) | `docker compose up -d --build api worker web` |
| Re-seed HR data | `docker compose run --rm generator python main.py --reset --seed-only` |
| Try the example questions | `python3 backend/scripts/try_questions.py` |

⚠️ `docker compose down -v` also deletes the database and uploaded files. Use it only for a
full reset.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Banner: "No model API key is configured" | `LLM_API_KEY` is empty in `.env`. Fill it in, then run `docker compose up -d` |
| Chat error: "rejected LLM_API_KEY (HTTP 401/403)" | Wrong or revoked key. Create a new one |
| Chat error: "rate limit was reached" | Free-tier limit. Wait a minute, or enable billing |
| Chat error: "Model API error 404" | Model name has changed. Pick a current one (see section 1) |
| Uploads stuck in "waiting" | `docker compose logs -f worker`. It waits until `LLM_API_KEY` is set |
| Document "failed" during embedding | Check `EMBED_MODEL`, then click reprocess in the Documents tab |
| `port is already allocated` | `ss -ltnp \| grep -E ':(3000\|8000\|5432)'` to find what holds the port |
