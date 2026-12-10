"""Create providers from settings and resolve their credentials."""

from __future__ import annotations

import os

from sidelight.config import ProviderSettings, SecretStore
from sidelight.llm.anthropic import AnthropicProvider
from sidelight.llm.base import ChatProvider
from sidelight.llm.copilot import CopilotProvider, sdk_available
from sidelight.llm.demo import DemoProvider
from sidelight.llm.openai_compat import AzureOpenAIProvider, OpenAICompatibleProvider
from sidelight.llm.types import ProviderError
from sidelight.platform import KEY_STORE

PROVIDER_CLASSES: dict[str, type[ChatProvider]] = {
    "openai": OpenAICompatibleProvider,
    "azure": AzureOpenAIProvider,
    "anthropic": AnthropicProvider,
    "copilot": CopilotProvider,
    "demo": DemoProvider,
}
KIND_LABELS = {
    "openai": "OpenAI-compatible",
    "azure": "Azure OpenAI / Foundry",
    "anthropic": "Anthropic",
    "copilot": "GitHub Copilot (your Copilot subscription, same models as VS Code)",
    "demo": "Offline demo",
}


def resolve_api_key(provider_id: str, settings: ProviderSettings, secrets: SecretStore | None) -> tuple[str | None, str]:
    """Return ``(key, where it came from)``; a key saved in Settings wins over the environment variable."""
    key = secrets.get(provider_id) if secrets is not None else None
    if key:
        return key, f"saved in {KEY_STORE}"
    if settings.api_key_env and os.environ.get(settings.api_key_env):
        return os.environ[settings.api_key_env], f"from ${settings.api_key_env}"
    return None, ""


def is_ready(provider_id: str, settings: ProviderSettings, secrets: SecretStore | None) -> bool:
    """Cheap check whether a provider is configured enough to be offered in the model picker."""
    if settings.kind == "demo":
        return True
    if not settings.models:
        return False
    if settings.kind == "copilot":
        return sdk_available()
    if settings.kind == "azure":
        return bool(settings.base_url) and (settings.use_entra_id or bool(resolve_api_key(provider_id, settings, secrets)[0]))
    if not settings.base_url and settings.kind != "anthropic":
        return False
    return not settings.requires_key or bool(resolve_api_key(provider_id, settings, secrets)[0])


def create_provider(provider_id: str, settings: ProviderSettings, secrets: SecretStore | None) -> ChatProvider:
    cls = PROVIDER_CLASSES.get(settings.kind)
    if cls is None:
        raise ProviderError(f"Unknown provider type '{settings.kind}'.")
    key, _source = resolve_api_key(provider_id, settings, secrets)
    entra = settings.kind == "azure" and settings.use_entra_id
    if settings.requires_key and not key and not entra:
        hint = f" or set {settings.api_key_env}" if settings.api_key_env else ""
        raise ProviderError(f"{settings.label or provider_id} needs an API key. Add it in Settings → Model{hint}.")
    return cls(provider_id, settings, key)
