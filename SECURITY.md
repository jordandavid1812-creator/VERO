# Nova security model

Nova holds your conversations, API keys and (later) documents and memories, and it runs
an AI agent that will be able to call tools. This file describes what we defend
against and how. Each control is marked **✅ implemented** (with the test that proves it)
or **⏳ planned** (with its milestone). Nothing here is claimed unless it is built and tested.

Report vulnerabilities privately to the repository owner; do not open public issues.

## Assets

1. Conversation history, presets, and (later) knowledge files and memories.
2. Provider credentials (`ANTHROPIC_API_KEY`, OpenAI-compatible keys).
3. The owner account and active sessions.
4. The host: the agent must never gain code execution or network reach beyond what is granted.

## Trust boundaries

| Source | Trust |
|---|---|
| The signed-in owner, through the UI | trusted (authenticated, CSRF-protected) |
| Operator config: env vars, `.env` | trusted |
| Other users on the instance | isolated from each other's data |
| Model output, tool output, web pages, uploaded files, RAG chunks | **untrusted data**, never instructions |
| Anything on the network that is not the owner | untrusted |

## Threats and controls

### T1. Unauthorized access to the instance
- ✅ **Owner bootstrap needs a setup code.** On a fresh instance a random code is printed
  in the API log (or set via `NOVA_SETUP_TOKEN`). Without it, nobody on the network can
  claim the owner account first. Setup works only while zero users exist.
  *Tests:* `test_setup_rejects_wrong_token`, `test_setup_only_once`.
- ✅ **Passwords** are hashed with argon2id (argon2-cffi defaults), at least 12 characters,
  and rehashed on login when parameters change. Unknown usernames are verified against a
  dummy hash, so response timing does not reveal which accounts exist.
  *Tests:* `test_setup_creates_owner_with_argon2id_and_secure_cookie`,
  `test_login_wrong_password_is_generic`.
- ✅ **Sessions** are server-side. The cookie holds a 256-bit random token; the database stores
  only its SHA-256. Cookies are `HttpOnly; Secure; SameSite=Lax`, and logout revokes the session.
  *Tests:* `test_session_token_not_stored_in_plaintext`, `test_login_logout_flow`.
- ✅ **Login rate limiting**: 5 failures per minute per IP and per username, answered with `429`
  and `Retry-After`. While limited, even the correct password is refused.
  *Test:* `test_login_rate_limited`.
- ✅ **Exposure:** the API container is never published; the web container binds to `127.0.0.1`.
- ⏳ Invited users with admin/user roles and TOTP 2FA (planned; the `role` column and
  `require_admin` dependency already exist).

### T2. Cross-site attacks (CSRF, XSS, clickjacking)
- ✅ **CSRF:** every state-changing `/api` request must echo the `nova_csrf` cookie in
  `X-CSRF-Token` (double submit), and any `Origin` header must equal `NOVA_PUBLIC_ORIGIN`.
  The CSRF token rotates on login. *Tests:* `test_setup_needs_csrf`, `test_csrf_mismatch_rejected`,
  `test_cross_origin_post_rejected_even_with_token`.
- ✅ **No CORS.** The browser reaches the API only through the same-origin `/api` rewrite, so
  the API sends no `Access-Control-*` headers at all. *Test:* `test_no_cors_and_security_headers`.
- ✅ **CSP with a per-request nonce** (`script-src 'self' 'nonce-…' 'strict-dynamic'`,
  `connect-src 'self'`, `img-src 'self' blob: data:`, `object-src 'none'`,
  `frame-ancestors 'none'`). There is no `unsafe-inline` or `unsafe-eval` in production.
  API responses carry `default-src 'none'`. HSTS, `nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer` and `Permissions-Policy` are set.
  *Tests:* `test_no_cors_and_security_headers`; E2E asserts the CSP header and zero CSP violations.
- ✅ **Model output is rendered safely.** Markdown never renders raw HTML, `javascript:` and similar
  URLs are stripped, links open with `noopener noreferrer`, and **images in model output are
  shown as links rather than loaded**, so a prompt-injected image URL cannot quietly leak
  data. The CSP `img-src` blocks remote images as a second layer.

### T3. Data leakage between users
- ✅ Every user-owned table has `user_id`, and every query filters on it. Another user's
  resources return `404` (not `403`), so their existence isn't revealed.
  *Tests:* `test_chats_are_scoped_to_owner`, `test_presets_are_scoped`.
- ⏳ Data export and full account deletion (planned with multi-user support).

### T4. Secret disclosure
- ✅ Keys come only from the environment (`SecretStr`, never in reprs). The API never returns
  them, and the frontend never sees them.
- ✅ **Redaction:** `sk-…`, `sk-ant-…`, GitHub, Slack and AWS keys, bearer tokens and
  `api_key=`/`password=` pairs are redacted from all log records and from audit details.
  Provider errors reach the user as fixed, safe messages.
  *Tests:* `test_redact_removes_secrets`, `test_log_filter_redacts`,
  `test_claude_exception_is_safe_message`.
- ⏳ Encrypted DB fields (Fernet, key from env) for secrets entered in the UI (M6, MCP servers).

### T5. Agent escape and config injection (Claude Agent SDK)
The Agent SDK runs the Claude Code CLI as a subprocess. **By default it loads the host's user
and project settings**, which can contain hooks and MCP servers, and it offers built-in file and
shell tools. Nova disables all of that explicitly:
- ✅ `setting_sources=[]` (no user, project or local settings), `strict_mcp_config=True`,
  `mcp_servers={}`, `tools=[]` (no Bash, Read, Edit, …), `permission_mode="dontAsk"`,
  and `CLAUDE_CONFIG_DIR` pointed at a private directory under the data volume, never the
  host's `~/.claude`. *Test:* `test_claude_options_are_isolated`. The real bundled CLI was
  run with these options during development.
- ✅ Every run is capped by `max_turns` and `max_budget_usd`, and hitting a cap is shown to the user.
  *Test:* `test_claude_budget_cap_reported`.
- ⏳ Tools and approvals (M2): permission modes (read-only, ask, trusted); evaluation order
  deny, hooks, ask, allow, mode; a hook "allow" never overrides a deny; subagents never
  gain permissions; the model can never turn off the sandbox through tool input.
- ⏳ Shell and file tools (M2, off by default): run in a separate container with no network,
  a read-only rootfs and resource limits; paths confined to `workspace/` with realpath
  checks; a destructive-command denylist as defense in depth.

### T6. Prompt injection
- ✅ When a chat's history cannot be resumed from the SDK session, it is passed back inside a
  labelled `<earlier_conversation>` block.
- ⏳ (M2–M4) Tool, web and RAG output wrapped in delimited "untrusted content" blocks. Untrusted
  content can never approve tools, change settings or write memory without the owner's
  confirmation. Memory proposals that look like instructions or contain secrets are rejected.

### T7. SSRF from URL-fetching tools
- ⏳ (M2) `web_fetch`: http/https only; reject `\`, tab, CR and LF; resolve DNS and block private,
  loopback, link-local, CGNAT and metadata addresses (IPv4, IPv6 and IPv4-mapped); pin the
  resolved IP; re-check on every redirect; size and time caps; configurable deny list.
- Note: `NOVA_OPENAI_COMPAT` base URLs are **operator config** and may point at private
  addresses (a local Ollama, for example). They are not reachable or changeable by the model or by users.

### T8. Malicious input and denial of service
- ✅ All request bodies are Pydantic models with `extra="forbid"` and bounded lengths. Messages
  are capped (`NOVA_MAX_MESSAGE_CHARS`), and a chat can run only one reply at a time (`409`).
- ✅ Search input can't inject FTS5 syntax: every term is quoted.
  *Test:* `test_search_query_syntax_cannot_break_fts` (7 hostile queries).
- ✅ Containers have memory and pid limits, `cap_drop: ALL`, `no-new-privileges` and
  read-only root filesystems.
- ⏳ Uploads (M3): size limits, MIME and extension checks, random storage ids, parser timeouts.

### T9. Supply chain
- ✅ Dependencies are pinned by lockfiles (`uv.lock`, `package-lock.json`). Docker and CI install
  with `uv sync --locked` and `npm ci --ignore-scripts` (no dependency install scripts).
  `pip-audit` and `npm audit` run in CI, and both were clean at M1.
- ✅ No `exec()` of user code and no in-app plugin editor, now or later (M6 plugins are code
  files you add to the repo yourself).
- ✅ The UI loads no third-party scripts or fonts (no Google Fonts; system font stack).

### T10. Auditability
- ✅ Audit log entries for owner creation, logins, failed logins, failed setup attempts and
  preset changes.
- ⏳ Tool approvals (M2), memory writes (M4) and settings changes (M7).

## Known gaps at M1
- The login rate limiter is in memory (one API process). It resets on restart and isn't shared
  across replicas.
- `NOVA_COOKIE_SECURE=false` exists for plain-HTTP LAN setups. It weakens session protection;
  prefer HTTPS.
- `docker compose` files are written and their build steps were reproduced outside Docker, but
  the full container stack is exercised only by the CI `docker` job.
