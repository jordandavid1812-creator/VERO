"""Application settings.

M1 reads defaults + environment. M7 adds config/settings.toml and DB layers.
Secrets are typed as SecretStr so they never appear in reprs or logs.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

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
    # Test-only deterministic provider. Never enable in production.
    enable_fake_provider: bool = False

    max_turns: int = Field(default=8, ge=1, le=100)
    max_budget_usd: float = Field(default=0.50, gt=0, le=100)
    max_message_chars: int = Field(default=32_000, ge=1, le=500_000)
    provider_timeout_seconds: float = Field(default=300.0, gt=0)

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
    shell_image: str = Field(default="python:3.12-slim", pattern=r"^[a-z0-9][a-z0-9._/:@-]*$")
    shell_timeout_seconds: int = Field(default=30, ge=1, le=600)
    shell_memory: str = Field(default="512m", pattern=r"^[0-9]+[kmg]$")
    shell_cpus: str = Field(default="1", pattern=r"^[0-9]+(\.[0-9]+)?$")

    log_level: str = "INFO"

    @field_validator("fetch_deny_domains", mode="before")
    @classmethod
    def _split_domains(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [d.strip().lower() for d in v.split(",") if d.strip()]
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
    def claude_home(self) -> Path:
        """Isolated config dir for the Agent SDK's CLI (never the user's ~/.claude)."""
        return (self.data_dir / "claude-home").resolve()

    @property
    def claude_cwd(self) -> Path:
        return (self.data_dir / "claude-cwd").resolve()

    @property
    def workspace_root(self) -> Path:
        """Root of per-user workspaces for the (opt-in) file and shell tools."""
        return (self.data_dir / "workspace").resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
