# Vero

A self-hosted personal AI assistant. Claude (through the Claude Agent SDK) is the
primary model, and any OpenAI-compatible endpoint (Ollama, OpenRouter, ...) can be
added as a plain chat model. Built security-first: see [SECURITY.md](SECURITY.md).

> **Status: M1 (core chat), M1.5 (accounts), M2 (agent loop and tools), M3 (knowledge:
> documents, search, citations, attachments), M4 (long-term memory you approve), M5
> (long-chat summaries, editing, retries, versions and branches), M6 (MCP connections
> you approve, operator hooks, skills) and M7 (layered settings, appearance, remappable
> shortcuts, read-only share links).**

## 5-minute quickstart

Requires Docker with Compose.

```bash
cp .env.example .env
# edit .env: set ANTHROPIC_API_KEY=sk-ant-...
docker compose up --build
```

1. Open <http://localhost:3000>.
2. Get the one-time setup code: `docker compose logs api | grep "SETUP CODE"`
   (or set `VERO_SETUP_TOKEN` in `.env` beforehand).
3. Create the owner account and start chatting.
4. Optional: in **Settings**, turn on two-factor sign-in, and invite other people with
   single-use invite links.

The web UI is published on `127.0.0.1` only. To use Vero from your phone or another
machine, put it behind an HTTPS reverse proxy (e.g. Caddy) and set
`VERO_PUBLIC_ORIGIN` to the exact URL you open (e.g. `https://vero.example.com`).

## Architecture

```mermaid
flowchart LR
    B[Browser<br/>phone / desktop] -- "same origin<br/>cookies + CSRF" --> W[web: Next.js<br/>CSP nonce proxy]
    W -- "/api/* rewrite<br/>SSE streaming" --> A[api: FastAPI]
    A --> DB[(SQLite<br/>users · sessions · invites · chats<br/>messages + FTS5 · presets · audit)]
    A --> R{Provider registry}
    R --> C[ClaudeProvider<br/>claude-agent-sdk<br/>isolated: no settings, tools, MCP]
    R --> O[OpenAICompatProvider<br/>httpx streaming]
    C --> AN[Anthropic API]
    O --> OL[Ollama / OpenRouter / ...]
```

- **web** (Next.js App Router, TypeScript, Tailwind): the only thing the browser talks to.
  `/api/*` is rewritten to the API container, so there is no CORS and cookies stay first-party.
- **api** (FastAPI, SQLAlchemy 2, Alembic): auth (invites, 2FA), account export and
  deletion, chats, presets, search, model routing.
  Chat replies stream as Server-Sent Events. Vero's database is the source of truth for
  history; Claude's Agent SDK session id is stored per chat so Claude can resume it.
- **Providers** share one small interface (`stream`, `complete`, `models`). Models are
  addressed as `<provider>:<model>`, e.g. `claude:claude-opus-5-5` or `ollama:llama3.2`.

```
vero/
├─ backend/   Python 3.12 · FastAPI · uv   (src/vero: api/ providers/ security/ services/ migrations/)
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
| Chat | Presets (system prompt + model + allowed tools + knowledge bases) | ✅ M1–M3 |
| Chat | Cost per message and per conversation (Claude) | ✅ M1 |
| Auth | Owner account at first run (setup code), argon2id, secure cookies, CSRF, login rate limit | ✅ M1 |
| Auth | Invite links (single use, expiring), admin/user roles, user removal | ✅ M1.5 |
| Auth | TOTP two-factor sign-in with recovery codes; password change signs out other devices | ✅ M1.5 |
| Data | Export everything as JSON; delete account (also erases the Agent SDK's local transcripts) | ✅ M1.5 |
| Agent | Tools: calculator, notes, to-dos with reminders, web fetch, web search (SearXNG/Brave/Tavily) | ✅ M2 |
| Agent | Tool calls shown as collapsible steps (helpers' steps nested), saved with the message | ✅ M2 |
| Agent | Approve / Deny / Always allow for risky calls; every decision audited | ✅ M2 |
| Agent | Permission modes read-only / ask (default) / trusted, plus your own allow/ask/deny rules | ✅ M2 |
| Agent | Helpers (subagents): read-only researcher and planner, never more access than the chat | ✅ M2 |
| Agent | SSRF-safe fetching (IP pinning, redirect and DNS-rebinding checks), untrusted-content wrapping | ✅ M2 |
| Agent | Workspace file tools and sandboxed shell (Docker, no network) — **off by default** | ✅ M2 (opt-in) |
| UI | Follows new output only while you're at the bottom ("Jump to latest"), copy reply / copy code, starter prompts | ✅ M2 |
| UI | Screen-reader announcements for finished replies and approvals; shortcuts: Ctrl/Cmd+Shift+O new chat, Ctrl/Cmd+K search, / focus message, Esc stop | ✅ M2 |
| Knowledge | Knowledge bases: upload PDF, Word, text, Markdown, HTML, CSV, JSON (drag and drop) | ✅ M3 |
| Knowledge | Scanned PDFs and photos of documents are read with local text recognition (OCR) | ✅ M4 |
| Knowledge | Large files upload in chunks; the size limit is an API setting (no web rebuild) | ✅ M4 |
| Knowledge | Search: BM25 keyword search, plus vector search merged by rank fusion when an embedding service is configured | ✅ M3 |
| Knowledge | Answers cite passages as [S1], [S2]; click a source to read the exact passage (with page number for PDFs) | ✅ M3 |
| Chat | Attach files and images to a message: small files go straight to the model, large ones are searched; images are seen by Claude | ✅ M3 |
| Memory | Vero suggests things to remember; nothing is saved until you click Save (or edit first) | ✅ M4 |
| Memory | Memory panel: review suggestions, add, edit, delete, forget everything, switch memory off | ✅ M4 |
| Memory | Saved memories are used in every chat; secrets and instruction-like suggestions are refused | ✅ M4 |
| Memory | After reading a web page or document, only suggestions in your own words get through | ✅ M4 |
| Chat | Temporary chats: no memory, not in history or search, erased after a day | ✅ M4 |
| Chat | Edit any message or retry any reply; every version is kept and ‹ › switches between them | ✅ M5 |
| Chat | Branch from any reply into a new, separate chat | ✅ M5 |
| Context | Long chats are summarised automatically (or on request); all messages stay, the summary is shown | ✅ M5 |
| Extensibility | MCP connections (local programs or remote servers) set up by the operator; each tool is off until the owner approves it, and off again if the server changes it | ✅ M6 |
| Extensibility | Operator hooks (`hooks.json`): refuse or pause tool calls, remove text from tool output, refuse messages, record finished replies. Stricter only | ✅ M6 |
| Extensibility | Skills: saved instruction sets; type `/name` or let Vero read one when it fits. The operator can share skills with everyone | ✅ M6 |
| Settings | Layered settings: default → server file → owner's workspace → you. Every setting shows where its value comes from | ✅ M7 |
| Settings | The owner can set defaults for everyone, lock a setting, or cap how far it goes (e.g. permission mode "Ask" at most) | ✅ M7 |
| UI | Accent colour (4), text size (4 steps), motion (follow device / reduced / full), drawn right on first load | ✅ M7 |
| UI | Every shortcut can be changed or switched off; Ctrl/Cmd+/ lists them; Ctrl/Cmd+Shift+C copies the last reply | ✅ M7 |
| Chat | Enter-to-send or Ctrl/Cmd+Enter, model for new chats, tool steps open or folded | ✅ M7 |
| Sharing | Read-only share links: **off by default**, members-only or public, expire, revocable, never indexed | ✅ M7 |
| Chat | Deep Research (the **Research** switch in the composer): the question is split into 3 to 6 sub-questions, each researched in parallel on the web and in your documents; findings are kept only if their quote is really in the source they cite; the report (summary, key findings, where sources disagree, open questions, an evidence table and the sources read) is saved as a note and can be downloaded as Markdown or printed to PDF. Live steps, Stop at any time, capped by sub-questions, sources, model calls and dollars | ✅ Smarter 1 |
| Operations | Usage and cost (sidebar: **Usage and cost**): every model call is recorded (tokens, cost, model, time, tool calls, never the text) and shown per day, feature (chat, research, scheduled tasks, titles, summaries, self-check, Auto), model and chat; the owner and admins also see spend per person. A monthly budget warns the owner and admins at 80% and at 100% stops model calls or moves them to the cheapest model. **Auto** thinking mode: rules (and, when unsure, one word from the fastest model) send simple messages to Quick and hard ones to Deep; each choice is shown on the reply and logged | ✅ Ops 1 |
| Operations | Prompt caching: Claude requests are ordered so the parts that don't change come first and stay byte-identical (system prompt, tool definitions, then skills, then memories, then the chat's summary; a replayed history before new attachments), so the cache built by the Claude Agent SDK is reused across turns. The dashboard shows the cache hit rate and, with `VERO_MODEL_INPUT_PRICES`, what it saved; a server with `DISABLE_PROMPT_CACHING` set is flagged there and in the log | ✅ Ops 2 |
| Operations | Quality tests (evals, see [evals/README.md](evals/README.md)): 24 cases in `evals/cases/` covering facts, reasoning, critical thinking, tool use, refusals and prompt-injection resistance, run through the real chat path with `make eval` (or `uv run vero-eval`). Deterministic checks plus an LLM grader with a rubric; a report per run, compared with the previous one, and a regression fails the command. CI runs them when the prompt, providers, modes, routing or cases change (against Claude when the repository has an `ANTHROPIC_API_KEY` secret) | ✅ Ops 3 |
| Operations | Private chats (the **Private** switch on a new chat, shown when a local model is set up, e.g. Ollama with `local: true`): answered only by the local model on your server, with no cloud model, web, tools, connections, memory, sharing, server voice or embeddings of its files, all enforced by the server. A green banner and a shield in the chat list mark it; tests assert it makes zero outbound network calls | ✅ Ops 4 |
| Chat | Thinking modes per chat: Quick (fastest model, no extended thinking), Think (default), Deep (strongest model, more thinking, higher cost cap); presets and your settings pick the default | ✅ Smarter 1 |
| Chat | Optional reasoning summary, folded under the reply; never logged, never shared | ✅ Smarter 1 |
| Memory | Knowledge graph: people, projects, places, organisations and goals, with dated facts (works on, decided, prefers, deadline, related to). Vero suggests, you approve; ask "what did I decide about X last month". List and graph views; edit, merge duplicates, delete | ✅ Smarter 1 |
| Chat | Self-check: Deep replies (or, by setting, any with facts, numbers, code or advice) get one review and at most one revision; a "Checked ✓" badge shows what was corrected and the first answer | ✅ Smarter 1 |
| Proactive | Scheduled tasks in plain language ("every weekday at 7am, brief me on …", "tomorrow at 9", "every 2 hours", or cron), in your time zone, daylight saving handled. Run history with output and cost, retries (2 min, then 4), pause, edit, run now, delete | ✅ Proactive 1 |
| Proactive | Watchers: check a page every 15 minutes to once a day for any change (new lines shown), a price below a number (optionally near some words), or a word appearing. Told once per change; news is counted in the sidebar | ✅ Proactive 2 |
| Proactive | Daily and weekly reviews (optional, in the Tasks panel): what you did, open and overdue to-dos, deadlines in the next 14 days, memory and graph suggestions, approvals and watcher news waiting, and 2 to 4 suggested next steps | ✅ Proactive 3 |
| Connected | Gmail and Google Calendar (your own Google OAuth client): search and read mail, save drafts, list events; **sending an email and creating an event always ask you first** and show the exact message or event. Least-privilege scopes, tokens encrypted on the server, refreshed server-side, revoked on disconnect | ✅ Proactive 4 |
| Connected | Notes and files (Settings → Notes and files): a read-only copy of an Obsidian vault folder on the server, the Notion pages you share with an integration, or a Google Drive folder, each in its own knowledge base. Synced hourly to daily or on demand, **only changed items copied again** (modified time, then SHA-256); deletions followed. Vero never writes back | ✅ Proactive 5 |
| Connected | Telegram: pair your account with a one-time code, then chat with Vero from Telegram. Reading works there; adding or updating a note or to-do can be approved with a button; **anything that sends, deletes, books or pays must be confirmed in the web app**. Unpaired accounts are ignored | ✅ Proactive 6 |
| Vision | Paste screenshots (Ctrl+V), drag and drop or pick photos and PDFs. Photos are scaled down and re-encoded in the browser, then cleaned again on the server: **location (EXIF/GPS) and other metadata are removed** before storing. PDFs up to 10 MB and 100 pages reach Claude as documents (it sees charts, scans and layout); others are read as text | ✅ Interaction 1 |
| Voice | Push to talk (tap, or hold and release) or hands-free (speech detected automatically), on desktop and phone. A live transcript shows while you talk; replies are read aloud sentence by sentence as they arrive; tap Stop or just start talking to interrupt. Speech to text uses your own server's service (OpenAI-compatible: OpenAI, Groq, or local Whisper/Speaches); speech uses on-device voices or an OpenAI-compatible service (OpenAI, Kokoro, Piper). **Recordings are not kept** unless you turn that on | ✅ Interaction 1 |
| Artifacts | Documents, tables (CSV export), charts, Mermaid diagrams and small HTML/JS apps open in a panel beside the chat. Edit them yourself or press "Ask Vero to change"; every change is a version you can compare (line diff) and restore. HTML and diagrams run only in a **sandboxed frame with no cookies, no access to Vero and no network** | ✅ Interaction 3 |
| Code runner | Vero runs Python (pandas, numpy, matplotlib, openpyxl) on CSV, Excel and JSON files attached to the chat and shows the printed results and charts. Each run is a fresh container: **no network, read-only, only the chosen files, CPU/memory/time limits, unprivileged user**. It asks first, showing the code; you can trust one chat so it stops asking. Off by default | ✅ Interaction 4 |
| Proactive | Notifications: a bell with everything (tasks that ran, watcher news, reminders that are due). Also sent to your browsers (Web Push, encrypted end to end), an email address you confirm with a code, or Telegram; each task and watcher picks its channels; quiet hours hold them until morning. The text is written by Vero's own templates, never by a web page or an email | ✅ Proactive 7 |
| Proactive | Scheduled runs may only read. Anything that writes, sends or deletes is queued as an approval request showing the exact input, **even in Trusted mode**; approving re-checks your current rules first | ✅ Proactive 1 |

## Configuration

All settings are environment variables (see [.env.example](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | – | Claude API key |
| `VERO_PUBLIC_ORIGIN` | `http://localhost:3000` | Exact origin users open; used by the CSRF Origin check |
| `VERO_DEFAULT_MODEL` | `claude:claude-opus-5-5` | Model for new chats |
| `VERO_CLAUDE_MODELS` | opus-5-5, sonnet-5-5, haiku-5-5 | Claude models in the picker |
| `VERO_OPENAI_COMPAT` | `[]` | JSON list of `{name, base_url, models, api_key_env, local}`. `local: true` (only accepted for loopback, private-network or `.local`/`.lan`-style addresses) makes the endpoint usable for Private chats |
| `VERO_CONNECTION_MAX_DAYS` | `180` | How long a connection's access (Google, Notion, Telegram, MCP sign-ins) works before it must be connected again. `0`: no expiry |
| `VERO_PRIVATE_MODEL` | first local model | The model new Private chats use, e.g. `ollama:llama3` |
| `VERO_MAX_TURNS` / `VERO_MAX_BUDGET_USD` | `8` / `0.50` | Caps on every Claude agent run |
| `VERO_DEEP_MAX_BUDGET_USD` | `1.00` | Cost cap for a turn in Deep mode |
| `VERO_SETUP_TOKEN` | random, logged | First-run setup code |
| `VERO_SECRET_KEY` | generated into `data/secret.key` | Fernet key for secrets in the DB (2FA seeds). Back it up |
| `VERO_INVITE_TTL_HOURS` | `72` | How long invite links stay valid |
| `VERO_COOKIE_SECURE` | `true` | Keep `true`; browsers accept Secure cookies on `http://localhost` |
| `VERO_SEARCH_PROVIDER` | `none` | `searxng`, `brave` or `tavily`; web search is offered only when set |
| `VERO_SEARXNG_URL` | – | Base URL of your SearXNG instance (JSON format must be enabled) |
| `BRAVE_API_KEY` / `TAVILY_API_KEY` | – | Key for the chosen search provider |
| `VERO_FETCH_DENY_DOMAINS` | – | Comma-separated domains (and subdomains) web fetch must never open |
| `VERO_FETCH_MAX_BYTES` / `VERO_FETCH_TIMEOUT_SECONDS` | `2000000` / `15` | Caps on each fetched page |
| `VERO_APPROVAL_TIMEOUT_SECONDS` | `300` | An unanswered approval is treated as Deny |
| `VERO_ENABLE_SUBAGENTS` | `true` | Offer the researcher and planner helpers |
| `VERO_ENABLE_FILE_TOOLS` | `false` | Per-user workspace in `data/workspace/<user>`; writes always ask |
| `VERO_UPLOAD_MAX_BYTES` | `25000000` | Largest upload (API setting only; big files are sent in chunks) |
| `VERO_OCR` | `auto` | Text recognition for scanned PDFs and photos of documents (`off` to disable) |
| `VERO_OCR_TIMEOUT_SECONDS` | `600` | Time limit for reading one file when OCR may be needed |
| `VERO_TEMPORARY_CHAT_HOURS` | `24` | Temporary chats are erased this long after they start |
| `VERO_COMPACT_AT_CHARS` | `240000` | Summarise older messages when what the model would see passes this many characters (about 4 per token); `0` = only on request |
| `VERO_SUMMARY_MAX_CHARS` | `6000` | Longest summary kept |
| `VERO_MCP_CONFIG` | `<data>/mcp.json` | MCP connections file (see below) |
| `VERO_MCP_TIMEOUT_SECONDS` | `60` | Time limit for connecting and for each connection tool call |
| `VERO_HOOKS_CONFIG` | `<data>/hooks.json` | Operator hooks file (see below) |
| `VERO_ENABLE_SKILLS` | `true` | Skills (each user's own, plus the operator's) |
| `VERO_SKILLS_DIR` | `<data>/skills` | Operator skills: `<dir>/<name>/SKILL.md` |
| `VERO_SETTINGS_FILE` | `<data>/settings.json` | Server layer of the layered settings (see below) |
| `VERO_USER_STORAGE_QUOTA_BYTES` | `1000000000` | Upload storage per user |
| `VERO_PARSE_TIMEOUT_SECONDS` | `60` | Files are read in a separate process that is killed after this |
| `VERO_PDF_NATIVE_MAX_BYTES` / `VERO_PDF_NATIVE_MAX_PAGES` | `10000000` / `100` | Attached PDFs up to this size go to Claude as documents; larger ones as extracted text |
| `VERO_INLINE_ATTACHMENT_CHARS` | `60000` | Attached text up to this size goes straight into the message |
| `VERO_EMBEDDING_PROVIDER` | `none` | `openai_compat` turns on vector search (any `/v1/embeddings` API: OpenAI, Voyage, Ollama, LM Studio) |
| `VERO_EMBEDDING_BASE_URL` / `VERO_EMBEDDING_MODEL` / `EMBEDDING_API_KEY` | – | The embedding service. Operator config, like `VERO_OPENAI_COMPAT` |
| `VERO_ENABLE_MEMORY` | `true` | Long-term memory (each user can also switch it off in the Memory panel) |
| `VERO_MEMORY_MAX_ITEMS` / `VERO_MEMORY_MAX_PENDING` | `300` / `20` | Saved memories, and suggestions waiting for review, per user |
| `VERO_MEMORY_PROMPT_CHARS` | `6000` | Characters of saved memories put into each chat (newest first; the rest via `memory_search`) |
| `VERO_ENABLE_SCHEDULER` | `true` | Run scheduled tasks, reviews and watchers in the API process |
| `VERO_GOOGLE_CLIENT_ID` / `VERO_GOOGLE_CLIENT_SECRET` | – | Your Google OAuth client, for Gmail and Calendar (see below). Off when unset |
| `VERO_OBSIDIAN_VAULTS` | – | Obsidian vaults on this server the owner may sync: `name=/path/to/vault,other=/path`. Only the owner sees them |
| `VERO_TELEGRAM_BOT_TOKEN` / `VERO_TELEGRAM_WEBHOOK_SECRET` | – | Your Telegram bot (from @BotFather) and a random secret of 32+ letters, digits, `_` or `-` that Telegram sends with every update. Off unless both are set |
| `VERO_TELEGRAM_BOT_USERNAME` | – | The bot's username, for the "Open in Telegram" pairing link |
| `VERO_VOICE_STT` | `off` | Speech to text: `openai` (any OpenAI-compatible `/audio/transcriptions`) or `off`. The mic button appears only when this is set |
| `VERO_VOICE_STT_URL` / `VERO_VOICE_STT_MODEL` / `VERO_VOICE_STT_API_KEY` | OpenAI / `whisper-1` / – | e.g. `http://localhost:8000/v1` and `Systran/faster-whisper-small` for a local Speaches server |
| `VERO_VOICE_TTS` | `browser` | Reading replies aloud: `browser` (on-device voices only), `openai` (any `/audio/speech`), or `off` |
| `VERO_VOICE_TTS_URL` / `VERO_VOICE_TTS_MODEL` / `VERO_VOICE_TTS_VOICE` / `VERO_VOICE_TTS_API_KEY` | OpenAI / `tts-1` / `alloy` / – | e.g. Kokoro-FastAPI: `http://localhost:8880/v1`, `kokoro`, `af_bella` |
| `VERO_VOICE_MAX_SECONDS` | `120` | Longest single recording |
| `VERO_MONTHLY_BUDGET_USD` | `0` (off) | Model budget per calendar month (UTC) for the whole server, in dollars. `VERO_BUDGET_WARN_PERCENT` (80): the owner and admins are notified. `VERO_BUDGET_ACTION`: `stop` (default, no model calls until the 1st) or `downgrade` (the cheapest model of the same provider) |
| `VERO_ROUTER_MODEL_CHECK` | `true` | Auto mode asks the fastest Claude model (one word) when its rules can't tell how hard a message is; `false`: such messages get Think |
| `VERO_MODEL_INPUT_PRICES` | `{}` | Input price per million tokens by model name, e.g. `{"claude-opus-5-5": 5}`, so the dashboard can show what prompt caching saved |
| `VERO_ENABLE_RESEARCH` | `true` | The Research switch. Its caps: `VERO_RESEARCH_MAX_QUESTIONS` (6), `VERO_RESEARCH_MAX_SOURCES` (12), `VERO_RESEARCH_SOURCES_PER_QUESTION` (3), `VERO_RESEARCH_MAX_CALLS` (10 model calls), `VERO_RESEARCH_MAX_BUDGET_USD` (1.00), `VERO_RESEARCH_CONCURRENCY` (3) |
| `VERO_SMTP_HOST` / `VERO_SMTP_PORT` / `VERO_SMTP_SECURITY` | – / `587` / `starttls` | Email notifications: your SMTP server (`starttls`, `ssl` or `none`). Off unless the host and `VERO_SMTP_FROM` are set. Vero only ever emails an address its user confirmed with a code |
| `VERO_SMTP_USERNAME` / `VERO_SMTP_PASSWORD` / `VERO_SMTP_FROM` | – | Login for that server, and the From address |
| `VERO_VAPID_SUBJECT` | `VERO_PUBLIC_ORIGIN` | Contact for browser push services (`mailto:you@example.com` or an https URL). The VAPID key is made on first use in `data/vapid_private.pem` |
| `VERO_ENABLE_ARTIFACTS` | `true` | Let Vero open documents, tables, charts, diagrams and HTML apps beside the chat |
| `VERO_ENABLE_CODE_RUNNER` | `false` | The Python code runner. Needs Docker on the host and the runner image built once: `docker build -t vero-python-runner:1 backend/sandbox/python-runner` (it is never pulled from a registry). Not available inside docker compose by design |
| `VERO_CODE_TIMEOUT_SECONDS` / `VERO_CODE_MEMORY` / `VERO_CODE_CPUS` | `60` / `1g` / `1` | Limits for each run; the container is removed when time runs out |
| `VERO_CODE_RUNTIME` | – | A stronger container runtime for code runs, e.g. `runsc` (gVisor) if installed |
| `VERO_ENABLE_SHELL_TOOL` | `false` | Runs commands in a throwaway Docker container (no network, read-only root, all capabilities dropped). Needs Docker on the host; not available inside docker compose by design (see SECURITY.md) |

### Connections (MCP), hooks and skills

**Connections** are added only by whoever runs the server, in `mcp.json`. Secrets stay in
the environment and are referenced as `${NAME}`:

```json
{
  "servers": {
    "files": {
      "command": "npx",
      "args": ["-y", "some-mcp-files-server", "/srv/shared"],
      "env": {"API_TOKEN": "${FILES_TOKEN}"},
      "tools": ["read_file", "list_directory"],
      "tool_risk": {"read_file": "safe", "list_directory": "safe"}
    },
    "sandboxed": {
      "command": "node",
      "args": ["/app/server.js"],
      "sandbox": {"image": "node:22-slim", "volumes": ["/srv/notes:/data:ro"]}
    },
    "tickets": {
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer ${TICKETS_TOKEN}"},
      "users": "all"
    },
    "calendar": {
      "url": "https://calendar.example.com/mcp",
      "auth": "oauth",
      "scope": "calendar.read"
    },
    "writer": {
      "url": "https://writer.example.com/mcp",
      "sampling": {"mode": "ask", "per_hour": 10, "max_usd_per_day": 0.5}
    }
  }
}
```

Options: `command`/`args`/`env`/`cwd` (local program) or `url`/`headers` (remote server);
`tools` (only these are offered), `risk` (default `exec`: asks every time) and `tool_risk`,
`users` (`owners` = owner and admins, the default; `all`), `timeout_seconds`, `enabled`,
`resources` (default `true`: the server's resources are offered as a "list" and a "read" tool),
`prompts` (default `true`: the server's prompts become `/connection-prompt` commands once the
owner approves each one; only a person can start one, the model can't).
A local program gets only the variables listed in `env` plus a few harmless system ones.

- `sandbox` (local programs): runs the program in Docker with no network, a read-only root,
  no capabilities and memory/CPU limits. Options: `image` (required), `network` (default
  `false`), `memory` (`512m`), `cpus` (`1`), `volumes` (`/host/path:/container/path[:ro|:rw]`,
  read-only by default). The image must contain the program. Needs Docker on the host; without
  it the connection stays off.
- `auth: "oauth"` (remote servers), with an optional `scope`: the connection shows **Needs
  sign-in** and a **Sign in** button in Settings → **Connections**. The service's own page opens
  in a new tab and sends you back to Vero. Tokens are stored encrypted; **Sign out** forgets
  them. Set `VERO_PUBLIC_ORIGIN` to the address you open Vero at, since the service sends the
  browser back to `<origin>/api/mcp/oauth/callback`.
- `sampling` (off unless given): lets the connection ask Vero's AI model to write text, which
  uses your model budget. It is only taken while one of the connection's tools is running in a
  chat. Options: `mode` (`ask`, the default: the person in that chat approves each request on
  an approval card; `auto`: no card), `model` (a Vero model id; default `VERO_DEFAULT_MODEL`),
  `max_tokens` (1000), `per_hour` (10), `max_usd_per_day` (0.5). The model gets only the
  server's request, no tools and nothing from your chats.

Addresses a remote server names during sign-in must be https and public; only the host you
wrote in `url` may be on your own network. A tool that declares an output format has it shown
for review and checked on every result. Results that read like instructions to the assistant are
marked as data and recorded in the audit log.

Changes to `mcp.json` and `hooks.json` are picked up within a few seconds (or press **Reload
files**); no restart needed. Then, in Settings → **Connections**, the owner reads
each tool's description and input and approves it. Tools appear to the model as
`mcp_<connection>_<tool>`, so permission rules and hooks can name them (`mcp_files_*`).

**Hooks** (`hooks.json`) can only make things stricter:

```json
{
  "pre_tool_use": [{"tools": ["web_fetch"], "match": "intranet\\.example", "action": "deny"},
                   {"tools": ["mcp_*"], "action": "ask"}],
  "post_tool_use": [{"tools": ["*"], "redact": "\\b\\d{3}-\\d{2}-\\d{4}\\b"}],
  "user_prompt_submit": [{"match": "(?i)password\\s*[:=]", "message": "Please don't paste passwords."}],
  "stop": [{"action": "audit"}]
}
```

If the file exists but can't be used, every tool call is refused until it is fixed; the
owner sees why in Settings → **Hooks**. Each pattern has half a second per check; one that
takes longer counts as a match (a redaction then withholds the whole output).

**Skills**: open Skills in the sidebar, give one a name, a "when to use it" line and the
instructions. Start a message with `/` to pick one. To share a skill with everyone, put
`<skills dir>/<name>/SKILL.md` on the server:

```markdown
---
name: weekly-report
description: Turn rough notes into my weekly status report
---
Use three headings: Done, Next, Blocked. One line per point.
```

Each user can switch a shared skill off for themselves with its **On** box in Skills.

### Layered settings and share links

Each setting is decided in layers; the first one that says something wins, in this order:

1. **The server file** (`settings.json`, read-only in the app; picked up within seconds).
   Its `locked` values apply to everyone, the owner included.
2. **The owner's workspace layer** (Settings → **Settings for everyone**): a lock, or a
   limit on how far a setting goes.
3. **Your own choice** (Settings → Appearance and chat, Keyboard, Tools, Memory).
4. The owner's or the server's **default**, then Vero's built-in default.

A limit can't be loosened by a lower layer: with two limits, the stricter one counts.
Each setting in the app is labelled **Default**, **Server**, **Workspace**, **Yours** or
**Locked by the owner / the server**.

```json
{
  "defaults": { "appearance.accent": "ocean" },
  "locked": { "memory.enabled": true },
  "max": { "tools.permission_mode": "ask", "sharing.links": "members" }
}
```

Keys: `appearance.accent`, `appearance.text_size`, `appearance.motion`,
`chat.enter_to_send`, `chat.default_model`, `chat.tool_steps`, `tools.permission_mode`,
`memory.enabled`, `shortcuts.enabled`, `shortcuts.keys`, `sharing.links`,
`sharing.max_days`. **If the file can't be read or has a mistake, every setting is locked
at its safe default** and the owner sees the error in Settings, until the file is fixed.
While someone's permission mode is limited or locked below Trusted, their own "allow"
rules are switched off (an "allow all tools" rule would be Trusted mode by another name).

**Share links** are off until the owner sets "Share links" to *People with an account
here* or *Anyone with the link*. A link holds a copy of the chat as it was when shared:
no tool steps, sources, memories or file contents, and no later messages. Only a hash of
the link is stored, so it can't be shown again. Links expire (at most `sharing.max_days`),
can be stopped by their owner or the server owner, and stop working at once if sharing is
turned off or narrowed. Shared pages are sent with `noindex` and `no-referrer`.

### Gmail and Google Calendar

Each person connects their own Google account in **Settings → Connected accounts**. The server
needs one Google OAuth client, which you create (Vero never uses a shared one):

1. In the Google Cloud console, create a project and enable the **Gmail API** and the
   **Google Calendar API**.
2. Set up the OAuth consent screen (type *External* is fine for personal use; add yourself
   and your family as test users while the app is in testing).
3. Create an OAuth client ID of type **Web application** with the authorised redirect URI
   `<VERO_PUBLIC_ORIGIN>/api/integrations/google/callback`
   (e.g. `https://vero.example.com/api/integrations/google/callback`).
4. Put the client ID and secret in `.env` as `VERO_GOOGLE_CLIENT_ID` and
   `VERO_GOOGLE_CLIENT_SECRET`, and restart.

Scopes asked for: `openid email`; for Gmail `gmail.readonly` + `gmail.compose`; for Calendar
`calendar.events`; for Drive `drive.readonly` (enable the **Google Drive API** too). Only the
boxes the person ticks are asked for.

### Telegram

1. Create a bot with @BotFather and copy its token.
2. Make a secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
3. Put them in `.env` as `VERO_TELEGRAM_BOT_TOKEN` and `VERO_TELEGRAM_WEBHOOK_SECRET` (and the
   bot's name as `VERO_TELEGRAM_BOT_USERNAME`), and restart. The server must be reachable over
   https at `VERO_PUBLIC_ORIGIN`.
4. As the owner, open **Settings → Connected accounts → Telegram** and click **Connect the bot
   to this server** (this registers the webhook with the secret).
5. Each person clicks **Pair Telegram** and sends the one-time code to the bot.

In Telegram, `/new` starts a new chat and `/help` explains. Each Telegram chat is also a
normal chat in the web app.

### Notifications

Each person sets them in **Settings → Notifications**: which channels (this browser, email,
Telegram), quiet hours, and a test. **Turn on for this browser** asks the browser's permission
and subscribes it; on a phone, add Vero to the home screen first (iOS needs that for push).
Push works only over https (or on localhost). Email needs `VERO_SMTP_*`; the address is used
only after the person types the 6-digit code sent to it. Telegram uses the paired account.
A task or watcher can pick its own channel in its panel ("Notify: …").

### Notes and files

In **Settings → Notes and files**, add a source. Each gets its own knowledge base named
"Obsidian: …", "Notion: …" or "Google Drive: …", which you can attach to chats like any other.

- **Obsidian:** list the vaults in `VERO_OBSIDIAN_VAULTS` (in Docker, mount them read-only,
  e.g. `- /home/me/Vault:/vaults/me:ro`). Markdown and text files are copied; hidden folders
  (`.obsidian`, `.trash`, `.git`), links and other files are skipped.
- **Notion:** create an *internal integration* at notion.so/my-integrations with only
  **Read content**, share the pages you want with it, and paste its token. The token is
  stored encrypted and never shown again.
- **Google Drive:** connect Google with *Drive (read-only)* ticked, then paste a folder id (the
  last part of the folder's address). Google Docs and Slides are copied as text, Sheets as CSV;
  PDFs, Word and text files as they are; subfolders are included.

Up to 500 items per source and 10 MB per file; the normal upload checks and your storage quota
apply.

### Tools and permissions

Settings → **Tools and permissions** chooses what happens when Vero wants a tool:

| Mode | Read-only tools (calculator, reading notes) | Web | Changing notes/to-dos | Files / shell |
|---|---|---|---|---|
| Read-only | run | ask | blocked | blocked |
| Ask (default) | run | ask | ask | ask |
| Trusted | run | run | run | ask |

Your own rules override the mode, in this order: **deny rules → hooks → ask rules →
allow rules → mode**. A deny always wins, and nothing the model writes can change these
settings. "Always allow" on an approval card adds an allow rule (for web fetch, only for
that site); it takes effect from your next message.

## Development

```bash
# backend
cd backend && uv sync && uv run vero            # http://127.0.0.1:8000
uv run pytest -q && uv run ruff check src tests && uv run mypy

# frontend (second terminal)
cd frontend && npm ci --ignore-scripts && npm run dev   # http://localhost:3000

# end-to-end (starts backend with an offline fake model + production Next server)
cd frontend && npm run build && npx playwright test
```

CI (`.github/workflows/ci.yml`) runs ruff, mypy, pytest, pip-audit, eslint, the Next
build, npm audit, Playwright, and a `docker compose` smoke test.

## Research

[docs/research-features-and-ux.md](docs/research-features-and-ux.md): which features from other
assistants are worth adding, and UI/UX practices, with sources and a proposed roadmap.
