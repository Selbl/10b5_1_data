"""The provider interface every LLM backend implements."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class ProviderError(RuntimeError):
    """The backend failed (network, HTTP error, bad response). Safe to retry later."""


class RefusalError(ProviderError):
    """The model declined to answer."""


class TruncatedError(ProviderError):
    """The output hit the token limit before the JSON was complete."""


@dataclass(frozen=True)
class ModelInfo:
    """Recorded on every output row so a run can be reproduced."""

    provider: str
    model: str
    quantization: str | None = None
    model_digest: str | None = None  # file hash for local models, None for APIs


@dataclass
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Request:
    custom_id: str
    system: str
    user: str


class Provider(ABC):
    """One LLM backend. Subclasses need only ``complete``; batch is optional.

    Every call is constrained to ``schema`` (a strict JSON schema) by the
    backend's own structured-output mechanism, so ``Completion.text`` should
    always be parseable JSON. The runner still validates it.
    """

    name: str = ""
    default_model: str | None = None
    supports_batch: bool = False
    is_local: bool = False

    def __init__(self, model: str | None = None, **options: Any) -> None:
        model = model or self.default_model
        if not model:
            raise ValueError(f"provider {self.name!r} needs --model")
        self.model = model
        self.options = options

    @abstractmethod
    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion: ...

    def info(self) -> ModelInfo:
        return ModelInfo(provider=self.name, model=self.model, quantization=self.options.get("quantization"))

    def complete_batch(
        self, requests: list[Request], schema: dict[str, Any]
    ) -> dict[str, Completion | ProviderError]:
        """Default: run one by one. API providers override with their batch endpoint."""
        out: dict[str, Completion | ProviderError] = {}
        for req in requests:
            try:
                out[req.custom_id] = self.complete(req.system, req.user, schema)
            except ProviderError as exc:
                out[req.custom_id] = exc
        return out

    def close(self) -> None:  # noqa: B027 - optional hook, most providers hold nothing
        """Release connections. Optional."""


def env_key(var: str, provider: str) -> str:
    """API keys come only from the environment, never from config files."""
    value = os.environ.get(var)
    if not value:
        raise ProviderError(f"set {var} in the environment to use --provider {provider}")
    return value
