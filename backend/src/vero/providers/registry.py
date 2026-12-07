from __future__ import annotations

from vero.config import Settings
from vero.providers.base import ChatProvider, ModelInfo
from vero.providers.claude import ClaudeProvider
from vero.providers.fake import FakeProvider
from vero.providers.openai_compat import OpenAICompatProvider


class UnknownModelError(ValueError):
    pass


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ChatProvider] = {}

    def register(self, provider: ChatProvider) -> None:
        if provider.name in self._providers:
            raise ValueError(f"duplicate provider name: {provider.name}")
        self._providers[provider.name] = provider

    def models(self) -> list[ModelInfo]:
        return [m for p in self._providers.values() for m in p.models()]

    def resolve(self, model_id: str) -> tuple[ChatProvider, str]:
        """Map "<provider>:<model>" to (provider, provider-local model name)."""
        for info in self.models():
            if info.id == model_id:
                return self._providers[info.provider], info.model
        raise UnknownModelError(model_id)

    def is_known(self, model_id: str) -> bool:
        return any(m.id == model_id for m in self.models())


def build_registry(settings: Settings) -> ProviderRegistry:
    reg = ProviderRegistry()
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
