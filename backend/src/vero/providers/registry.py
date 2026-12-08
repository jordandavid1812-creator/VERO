from __future__ import annotations

import logging
from typing import Any

from vero.config import Settings
from vero.providers.base import ChatProvider, ModelInfo
from vero.providers.claude import ClaudeProvider, prompt_caching_disabled
from vero.providers.fake import FakeProvider
from vero.providers.openai_compat import OpenAICompatProvider

log = logging.getLogger(__name__)


class UnknownModelError(ValueError):
    pass


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ChatProvider] = {}
        # services/usage.Meter, set by the app: every provider handed out records its
        # calls and applies the monthly budget.
        self.meter: Any = None

    def register(self, provider: ChatProvider) -> None:
        if provider.name in self._providers:
            raise ValueError(f"duplicate provider name: {provider.name}")
        self._providers[provider.name] = provider

    def models(self) -> list[ModelInfo]:
        return [m for p in self._providers.values() for m in p.models()]

    def resolve(self, model_id: str) -> tuple[ChatProvider, str]:
        """Map "<provider>:<model>" to (provider, provider-local model name)."""
        models = self.models()
        for info in models:
            if info.id == model_id:
                provider = self._providers[info.provider]
                if self.meter is not None:
                    provider = self.meter.wrap(provider, model_id, models)
                return provider, info.model
        raise UnknownModelError(model_id)

    def local_models(self) -> list[ModelInfo]:
        """Models of providers marked local (on this machine or the owner's network)."""
        return [
            m for m in self.models() if getattr(self._providers[m.provider], "local", False) is True
        ]

    def private_model(self, wanted: str | None = None) -> str | None:
        """The model Private chats use: `wanted` if it is local, else the first local
        model; None when there is no local model (no Private chats)."""
        local = [m.id for m in self.local_models()]
        if wanted and wanted in local:
            return wanted
        return local[0] if local else None

    def is_local(self, model_id: str) -> bool:
        return any(m.id == model_id for m in self.local_models())

    def provider(self, name: str) -> ChatProvider:
        """The provider itself, unwrapped (tests and diagnostics)."""
        return self._providers[name]

    def is_known(self, model_id: str) -> bool:
        return any(m.id == model_id for m in self.models())


def build_registry(settings: Settings) -> ProviderRegistry:
    reg = ProviderRegistry()
    if prompt_caching_disabled():
        log.warning(
            "DISABLE_PROMPT_CACHING is set: Claude requests won't reuse cached prompts, "
            "so every turn pays full price for the system prompt, tools and history."
        )
    reg.register(
        ClaudeProvider(
            models=settings.claude_models,
            claude_home=settings.claude_home,
            cwd=settings.claude_cwd,
            api_key=settings.anthropic_api_key.get_secret_value()
            if settings.anthropic_api_key
            else None,
        )
    )
    for ep in settings.openai_compat:
        if ep.name in {"claude", "fake"}:
            raise ValueError(f"reserved provider name: {ep.name}")
        reg.register(OpenAICompatProvider(ep, timeout=settings.provider_timeout_seconds))
    if settings.enable_fake_provider:
        reg.register(FakeProvider())
    return reg
