"""Application settings.

M1 reads defaults + environment. M7 adds config/settings.toml and DB layers.
Secrets are typed as SecretStr so they never appear in reprs or logs.
"""

from __future__ import annotations

import ipaddress
import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_CLAUDE_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]


class OpenAICompatEndpoint(BaseModel):
    """An operator-configured OpenAI-compatible endpoint (Ollama, OpenRouter, ...).

    The base URL is trusted configuration (it may legitimately be a private
    address such as a local Ollama), so it is not subject to the SSRF rules
    that apply to model-requested URLs.
    """

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    base_url: str = Field(pattern=r"^https?://")
    models: list[str] = Field(min_length=1)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]*$")
    # Runs on this machine or the owner's own network (Ollama, LM Studio...): usable for
    # Private chats. Checked: the address must be local (see local_host).
    local: bool = False

    @field_validator("local")
    @classmethod
    def _local_address(cls, v: bool, info: Any) -> bool:
        if v and not local_host(urlsplit(str(info.data.get("base_url", ""))).hostname or ""):
            raise ValueError(
                "a local endpoint must use a loopback or private address, or a single-label "
                "or .local/.lan/.internal host name"
            )
        return v


def local_host(host: str) -> bool:
    """Is this host on this machine or a private network? IP literals must be loopback,
    private or link-local; names must be localhost, a single label (a Docker or LAN host
    such as "ollama") or end in .local, .lan, .internal or .home.arpa."""
    host = host.strip("[]").lower().rstrip(".")
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (
            host == "localhost"
            or "." not in host
            or host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa"))
        )
    return ip.is_loopback or ip.is_private or ip.is_link_local


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VERO_", env_file=None, extra="ignore", case_sensitive=False
    )

    data_dir: Path = Path("data")
    database_url: str | None = None

    # Public origin the browser uses (Next.js). Used for the Origin check.
    public_origin: str = "http://localhost:3000"
    cookie_secure: bool = True
    session_ttl_hours: int = Field(default=24 * 14, ge=1, le=24 * 90)
    # Only trust X-Forwarded-For when the API sits behind our own proxy.
    trust_forwarded_for: bool = False

    setup_token: SecretStr | None = None
    # Fernet key for secrets stored in the DB (TOTP seeds, later MCP credentials).
    # If unset, a key is generated once into <data_dir>/secret.key (mode 0600).
    secret_key: SecretStr | None = None

    login_max_attempts: int = Field(default=5, ge=1)
    login_window_seconds: int = Field(default=60, ge=1)
    invite_ttl_hours: int = Field(default=72, ge=1, le=24 * 30)
    mfa_challenge_seconds: int = Field(default=300, ge=30, le=3600)

    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY", "VERO_ANTHROPIC_API_KEY")
    )
    claude_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CLAUDE_MODELS)
    )
    default_model: str = "claude:claude-opus-5-5"
    openai_compat: Annotated[list[OpenAICompatEndpoint], NoDecode] = Field(default_factory=list)
    # Private chats use this model ("<endpoint>:<model>" of a local endpoint); empty: the
    # first model of the first local endpoint. No local endpoint: no Private chats.
    private_model: str | None = None
    # Test-only deterministic provider. Never enable in production.
    enable_fake_provider: bool = False

    max_turns: int = Field(default=8, ge=1, le=100)
    max_budget_usd: float = Field(default=0.50, gt=0, le=100)
    # Deep mode may spend more per turn (never less than max_budget_usd).
    deep_max_budget_usd: float = Field(default=1.00, gt=0, le=100)
    max_message_chars: int = Field(default=32_000, ge=1, le=500_000)
    provider_timeout_seconds: float = Field(default=300.0, gt=0)
    # Compaction (M5): when the messages the model would see pass this many characters
    # (roughly 4 per token), older ones are condensed into a summary. 0 turns it off;
    # the user can still summarise a chat by hand.
    compact_at_chars: int = Field(default=240_000, ge=0, le=2_000_000)
    summary_max_chars: int = Field(default=6_000, ge=500, le=50_000)

    # -- agent tools (M2) -------------------------------------------------------------
    # Web search backend: none | searxng | brave | tavily. The tool is offered only
    # when a backend is configured.
    search_provider: Literal["none", "searxng", "brave", "tavily"] = "none"
    searxng_url: str | None = Field(default=None, pattern=r"^https?://")
    brave_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("BRAVE_API_KEY", "VERO_BRAVE_API_KEY")
    )
    tavily_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("TAVILY_API_KEY", "VERO_TAVILY_API_KEY")
    )
    # web_fetch limits and deny list (comma-separated domains; subdomains included).
    fetch_deny_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)
    fetch_max_bytes: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    fetch_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    fetch_max_redirects: int = Field(default=5, ge=0, le=10)
    # Characters of tool output handed back to the model per call.
    tool_output_max_chars: int = Field(default=20_000, ge=1_000, le=200_000)
    # How long a tool call waits for the user's Approve/Deny before it is denied.
    approval_timeout_seconds: int = Field(default=300, ge=10, le=3600)
    enable_subagents: bool = True
    # Workspace file tools and the shell tool are OFF by default (see SECURITY.md).
    enable_file_tools: bool = False
    enable_shell_tool: bool = False
    # Code runner (python_run): Python in a throwaway container, OFF by default. Needs Docker
    # on the host and the runner image (backend/sandbox/python-runner). code_runtime: an
    # optional stronger container runtime, e.g. "runsc" (gVisor).
    enable_code_runner: bool = False
    # Artifacts: documents, tables, charts, diagrams and HTML apps beside the chat.
    enable_artifacts: bool = True
    # Deep Research (services/research.py): the "Research" switch in the composer. Each run is
    # capped: sub-questions, sources read, model calls and dollars.
    enable_research: bool = True
    research_max_questions: int = Field(default=6, ge=1, le=8)
    research_max_sources: int = Field(default=12, ge=1, le=40)
    research_sources_per_question: int = Field(default=3, ge=1, le=6)
    research_max_calls: int = Field(default=10, ge=2, le=30)
    research_max_budget_usd: float = Field(default=1.0, gt=0, le=20)
    research_concurrency: int = Field(default=3, ge=1, le=6)
    # Usage and cost (services/usage.py). The monthly budget covers every model call on
    # this server (all users, all features), in US dollars; 0 turns it off. At
    # budget_warn_percent the owner and admins are told; at 100% calls stop ("stop") or
    # move to the cheapest model of the same provider ("downgrade").
    monthly_budget_usd: float = Field(default=0.0, ge=0, le=100_000)
    budget_action: Literal["stop", "downgrade"] = "stop"
    budget_warn_percent: int = Field(default=80, ge=1, le=99)
    # Auto mode: when the rules can't tell how hard a message is, ask the fastest model
    # (one word back). Off: such messages get Think.
    router_model_check: bool = True
    # Input price per million tokens, by model name, to show what prompt caching saved
    # (e.g. {"claude-opus-5-5": 5.0}). Unknown models show saved tokens only.
    model_input_prices: dict[str, float] = Field(default_factory=dict)
    # Voice. Speech to text needs a server (nothing is sent to a browser vendor's cloud):
    # "openai" is any OpenAI-compatible /audio/transcriptions endpoint (OpenAI, Groq, or a
    # local faster-whisper / Speaches server). Text to speech: "browser" uses only voices that
    # run on the device; "openai" any /audio/speech endpoint (OpenAI, Kokoro-FastAPI,
    # Speaches/Piper). "fake" is for tests and needs enable_fake_provider.
    voice_stt: Literal["off", "openai", "fake"] = "off"
    voice_stt_url: str = "https://api.openai.com/v1"
    voice_stt_model: str = "whisper-1"
    voice_stt_api_key: SecretStr | None = None
    voice_tts: Literal["off", "browser", "openai", "fake"] = "browser"
    voice_tts_url: str = "https://api.openai.com/v1"
    voice_tts_model: str = "tts-1"
    voice_tts_voice: str = "alloy"
    voice_tts_api_key: SecretStr | None = None
    voice_max_seconds: int = Field(default=120, ge=5, le=600)
    # Notifications by email: an SMTP server you control or trust (only ever sends to the
    # address each user verified with a code). Off unless host and from are set.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    # Web Push: who runs this server (mailto: or https:); defaults to the public origin.
    vapid_subject: str | None = None
    code_image: str = Field(default="vero-python-runner:1", pattern=r"^[a-z0-9][a-z0-9._/:@-]*$")
    code_timeout_seconds: int = Field(default=60, ge=5, le=600)
    code_memory: str = Field(default="1g", pattern=r"^[0-9]+[kmg]$")
    code_cpus: str = Field(default="1", pattern=r"^[0-9]+(\.[0-9]+)?$")
    code_runtime: str | None = Field(default=None, pattern=r"^[a-z0-9_-]{1,40}$")
    shell_image: str = Field(default="python:3.12-slim", pattern=r"^[a-z0-9][a-z0-9._/:@-]*$")
    shell_timeout_seconds: int = Field(default=30, ge=1, le=600)
    shell_memory: str = Field(default="512m", pattern=r"^[0-9]+[kmg]$")
    shell_cpus: str = Field(default="1", pattern=r"^[0-9]+(\.[0-9]+)?$")

    # -- memory (M4) -------------------------------------------------------------------
    # Long-term memory. The model can only *propose* memories; the user approves each one.
    enable_memory: bool = True
    # Runs scheduled tasks in the API process (one claim per run, so several processes are safe).
    enable_scheduler: bool = True
    # Google sign-in for Gmail and Calendar (your own OAuth client; off when unset).
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    # How long a connection's credential (Google, Notion, Telegram, MCP sign-ins) works
    # before the person must connect again. 0: no expiry.
    connection_max_days: int = Field(default=180, ge=0, le=3650)
    # Telegram bot (chat with Vero from Telegram). Off unless both are set; the secret
    # (32+ letters, digits, _ or -) is what Telegram sends back on every webhook call.
    telegram_bot_token: SecretStr | None = None
    telegram_webhook_secret: SecretStr | None = None
    telegram_bot_username: str | None = None
    # Obsidian vaults on this server the owner may sync: "name=/path,other=/path".
    obsidian_vaults: Annotated[dict[str, str], NoDecode] = Field(default_factory=dict)
    # Saved memories per user, and proposals waiting for review.
    memory_max_items: int = Field(default=300, ge=1, le=5_000)
    memory_max_pending: int = Field(default=20, ge=1, le=200)
    # Characters of saved memories put into each conversation (newest first); the rest
    # are reachable through memory_search.
    memory_prompt_chars: int = Field(default=6_000, ge=500, le=50_000)
    # Temporary chats (no memory, not in history) are erased this long after they start.
    temporary_chat_hours: float = Field(default=24.0, gt=0, le=24 * 30)

    # -- knowledge (M3) ----------------------------------------------------------------
    upload_max_bytes: int = Field(default=25_000_000, ge=10_000, le=200_000_000)
    # Total stored upload bytes per user.
    user_storage_quota_bytes: int = Field(default=1_000_000_000, ge=1_000_000)
    parse_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    # Characters of extracted text kept per document.
    max_document_chars: int = Field(default=5_000_000, ge=10_000, le=50_000_000)
    # Attached files up to this many characters (in total) go straight into the
    # message; larger ones are searched with knowledge_search instead.
    inline_attachment_chars: int = Field(default=60_000, ge=0, le=500_000)
    # PDFs up to this size and page count go to Claude as documents (it sees charts, scans
    # and layout); larger ones, and other providers, get the extracted text.
    pdf_native_max_bytes: int = Field(default=10_000_000, ge=0, le=32_000_000)
    pdf_native_max_pages: int = Field(default=100, ge=0, le=600)
    # Text recognition for scanned PDFs and photos of documents (local, RapidOCR).
    # "auto": on when the OCR package is installed (it is, by default); "off": never.
    ocr: Literal["auto", "off"] = "auto"
    # Time limit for reading one file when OCR may be needed (scans are slow).
    ocr_timeout_seconds: float = Field(default=600.0, gt=0, le=7200)
    # Optional vector search. "none" = keyword (BM25) search only. "openai_compat"
    # works with any /v1/embeddings endpoint (OpenAI, Voyage, Ollama, LM Studio...).
    embedding_provider: Literal["none", "openai_compat"] = "none"
    embedding_base_url: str | None = Field(default=None, pattern=r"^https?://")
    embedding_model: str | None = Field(default=None, max_length=200)
    embedding_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EMBEDDING_API_KEY", "VERO_EMBEDDING_API_KEY"),
    )
    embedding_batch_size: int = Field(default=32, ge=1, le=512)

    # -- extensibility (M6) ---------------------------------------------------------------
    # MCP connections and hooks are defined by the server operator in JSON files; the web
    # UI can review and approve, never add. Defaults: <data dir>/mcp.json, hooks.json.
    mcp_config: Path | None = None
    hooks_config: Path | None = None
    # Operator's layered settings: defaults, locks and limits (default <data>/settings.json).
    settings_file: Path | None = None
    mcp_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    # Skills: saved instruction sets. Users make their own in the app; the operator can
    # share more as <skills dir>/<name>/SKILL.md (default <data dir>/skills).
    enable_skills: bool = True
    skills_dir: Path | None = None

    log_level: str = "INFO"

    @field_validator("fetch_deny_domains", mode="before")
    @classmethod
    def _split_domains(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [d.strip().lower() for d in v.split(",") if d.strip()]
        return v

    @field_validator("obsidian_vaults", mode="before")
    @classmethod
    def _split_vaults(cls, v: Any) -> Any:
        if isinstance(v, str):
            out = {}
            for part in v.split(","):
                name, _, path = part.partition("=")
                if name.strip() and path.strip():
                    out[name.strip()] = path.strip()
            return out
        return v

    @field_validator("claude_models", mode="before")
    @classmethod
    def _split_models(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [m.strip() for m in v.split(",") if m.strip()]
        return v

    @field_validator("openai_compat", mode="before")
    @classmethod
    def _parse_compat(cls, v: Any) -> Any:
        if isinstance(v, str):
            return json.loads(v) if v.strip() else []
        return v

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'vero.db').resolve().as_posix()}"

    @property
    def uploads_dir(self) -> Path:
        return (self.data_dir / "uploads").resolve()

    @property
    def ocr_enabled(self) -> bool:
        from vero.knowledge.ocr import ocr_available

        return self.ocr == "auto" and ocr_available()

    @property
    def embeddings_enabled(self) -> bool:
        return (
            self.embedding_provider == "openai_compat"
            and bool(self.embedding_base_url)
            and bool(self.embedding_model)
        )

    @property
    def claude_home(self) -> Path:
        """Isolated config dir for the Agent SDK's CLI (never the user's ~/.claude)."""
        return (self.data_dir / "claude-home").resolve()

    @property
    def claude_cwd(self) -> Path:
        return (self.data_dir / "claude-cwd").resolve()

    @property
    def mcp_config_path(self) -> Path:
        return (self.mcp_config or self.data_dir / "mcp.json").resolve()

    @property
    def hooks_config_path(self) -> Path:
        return (self.hooks_config or self.data_dir / "hooks.json").resolve()

    @property
    def settings_file_path(self) -> Path:
        return (self.settings_file or self.data_dir / "settings.json").resolve()

    @property
    def skills_path(self) -> Path:
        return (self.skills_dir or self.data_dir / "skills").resolve()

    @property
    def workspace_root(self) -> Path:
        """Root of per-user workspaces for the (opt-in) file and shell tools."""
        return (self.data_dir / "workspace").resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
