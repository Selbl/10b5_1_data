"""Provider registry: ``--provider <key>`` picks one of these."""

from __future__ import annotations

from typing import Any

from tenb51.extract.providers.base import (
    Completion,
    ModelInfo,
    Provider,
    ProviderError,
    RefusalError,
    Request,
    TruncatedError,
)

DEFAULT_PROVIDER = "ollama"

_REGISTRY: dict[str, tuple[str, str]] = {
    "ollama": ("tenb51.extract.providers.ollama", "OllamaProvider"),
    "mlx": ("tenb51.extract.providers.mlx", "MlxProvider"),
    "openai-compatible": ("tenb51.extract.providers.openai_compat", "OpenAICompatibleProvider"),
    "anthropic": ("tenb51.extract.providers.anthropic", "AnthropicProvider"),
    "openai": ("tenb51.extract.providers.openai_compat", "OpenAIProvider"),
    "gemini": ("tenb51.extract.providers.openai_compat", "GeminiProvider"),
}


def list_providers() -> list[str]:
    return list(_REGISTRY)


def register(key: str, module: str, cls: str) -> None:
    """Add a backend without editing this file (for plugins and tests)."""
    _REGISTRY[key] = (module, cls)


def get_provider(name: str = DEFAULT_PROVIDER, model: str | None = None, **options: Any) -> Provider:
    if name not in _REGISTRY:
        raise ValueError(f"unknown provider {name!r}; choose from {', '.join(_REGISTRY)}")
    import importlib

    module, cls = _REGISTRY[name]
    return getattr(importlib.import_module(module), cls)(model, **options)


__all__ = [
    "DEFAULT_PROVIDER",
    "Completion",
    "ModelInfo",
    "Provider",
    "ProviderError",
    "RefusalError",
    "Request",
    "TruncatedError",
    "get_provider",
    "list_providers",
    "register",
]
