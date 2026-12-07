# Nova

A self-hosted personal AI assistant. Claude (through the Claude Agent SDK) is the
primary model, and any OpenAI-compatible endpoint (Ollama, OpenRouter, ...) can be
added as a plain chat model. Built security-first: see [SECURITY.md](SECURITY.md).

> **Status: milestone M1 (core chat).** Tools, RAG, memory, context management,
> extensibility and layered settings are planned (M2–M7) and **not built yet**.

## 5-minute quickstart

Requires Docker with Compose.

```bash
cp .env.example .env
# edit .env: set ANTHROPIC_API_KEY=sk-ant-...
docker compose up --build
```

1. Open <http://localhost:3000>.
2. Get the one-time setup code: `docker compose logs api | grep "SETUP CODE"`
   (or set `NOVA_SETUP_TOKEN` in `.env` beforehand).
3. Create the owner account and start chatting.

The web UI is published on `127.0.0.1` only. To use Nova from your phone or another
machine, put it behind an HTTPS reverse proxy (e.g. Caddy) and set
`NOVA_PUBLIC_ORIGIN` to the exact URL you open (e.g. `https://nova.example.com`).

## Architecture

```mermaid
flowchart LR
    B[Browser<br/>phone / desktop] -- "same origin<br/>cookies + CSRF" --> W[web: Next.js<br/>CSP nonce proxy]
    W -- "/api/* rewrite<br/>SSE streaming" --> A[api: FastAPI]
    A --> DB[(SQLite<br/>users · sessions · chats<br/>messages + FTS5 · presets · audit)]
    A --> R{Provider registry}
    R --> C[ClaudeProvider<br/>claude-agent-sdk<br/>isolated: no settings, tools, MCP]
    R --> O[OpenAICompatProvider<br/>httpx streaming]
    C --> AN[Anthropic API]
    O --> OL[Ollama / OpenRouter / ...]
```

- **web** (Next.js App Router, TypeScript, Tailwind): the only thing the browser talks to.
  `/api/*` is rewritten to the API container, so there is no CORS and cookies stay first-party.
- **api** (FastAPI, SQLAlchemy 2, Alembic): auth, chats, presets, search, model routing.
  Chat replies stream as Server-Sent Events. Nova's database is the source of truth for
  history; Claude's Agent SDK session id is stored per chat so Claude can resume it.
- **Providers** share one small interface (`stream`, `complete`, `models`). Models are
  addressed as `<provider>:<model>`, e.g. `claude:claude-opus-5-5` or `ollama:llama3.2`.

```
nova/
├─ backend/   Python 3.12 · FastAPI · uv   (src/nova: api/ providers/ security/ services/ migrations/)
├─ frontend/  Next.js · TS · Tailwind       (app/ components/ lib/ proxy.ts e2e/)
├─ docker-compose.yml · .env.example · SECURITY.md · .github/workflows/ci.yml
```

## Features

| Area | Feature | Status |
|---|---|---|
| Chat | Streaming replies (SSE), stop button, history, per-message model switch | ✅ M1 |
| Chat | Auto-generated titles (background), rename, delete | ✅ M1 |
| Chat | Full-text search across chats (SQLite FTS5, user-scoped) | ✅ M1 |
| Chat | Markdown + code highlighting (no raw HTML, no remote images) | ✅ M1 |
| Chat | Model picker: Claude models + configured OpenAI-compatible models | ✅ M1 |
| Chat | Presets (system prompt + model; tools/knowledge fields stored for M2/M3) | ✅ M1 |
| Chat | Cost per message and per conversation (Claude) | ✅ M1 |
| Auth | Owner account at first run (setup code), argon2id, secure cookies, CSRF, login rate limit | ✅ M1 |
| Auth | Invited users with roles, TOTP 2FA | ⏳ planned |
| Agent | Tools (web search/fetch, notes, todos, calculator), approvals, subagents | ⏳ M2 |
| Knowledge | Uploads, hybrid BM25 + vector search, citations | ⏳ M3 |
| Memory | Long-term memory with approval panel and audit | ⏳ M4 |
| Context | Auto-compaction, session fork from any message | ⏳ M5 |
| Extensibility | External MCP servers, hooks, skills | ⏳ M6 |
| Settings | Layered settings with provenance in the UI | ⏳ M7 |

## Configuration

All settings are environment variables (see [.env.example](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | – | Claude API key |
| `NOVA_PUBLIC_ORIGIN` | `http://localhost:3000` | Exact origin users open; used by the CSRF Origin check |
| `NOVA_DEFAULT_MODEL` | `claude:claude-opus-5-5` | Model for new chats |
| `NOVA_CLAUDE_MODELS` | opus-5-5, sonnet-5-5, haiku-5-5 | Claude models in the picker |
| `NOVA_OPENAI_COMPAT` | `[]` | JSON list of `{name, base_url, models, api_key_env}` |
| `NOVA_MAX_TURNS` / `NOVA_MAX_BUDGET_USD` | `8` / `0.50` | Caps on every Claude agent run |
| `NOVA_SETUP_TOKEN` | random, logged | First-run setup code |
| `NOVA_COOKIE_SECURE` | `true` | Keep `true`; browsers accept Secure cookies on `http://localhost` |

## Development

```bash
# backend
cd backend && uv sync && uv run nova            # http://127.0.0.1:8000
uv run pytest -q && uv run ruff check src tests && uv run mypy

# frontend (second terminal)
cd frontend && npm ci --ignore-scripts && npm run dev   # http://localhost:3000

# end-to-end (starts backend with an offline fake model + production Next server)
cd frontend && npm run build && npx playwright test
```

CI (`.github/workflows/ci.yml`) runs ruff, mypy, pytest, pip-audit, eslint, the Next
build, npm audit, Playwright, and a `docker compose` smoke test.
