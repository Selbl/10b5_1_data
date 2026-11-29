"""Any server that speaks the OpenAI chat-completions API with json_schema output.

Covers LM Studio, llama.cpp ``llama-server``, vLLM and mlx-lm's server on the
local side, plus the OpenAI and Gemini APIs (Gemini through its
OpenAI-compatible endpoint).
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from tenb51.extract.providers.base import (
    Completion,
    Provider,
    ProviderError,
    RefusalError,
    TruncatedError,
    env_key,
)


class OpenAICompatibleProvider(Provider):
    name = "openai-compatible"
    is_local = True
    default_base_url = "http://localhost:1234/v1"  # LM Studio's default
    api_key_env: str | None = None
    send_sampling = True  # temperature/seed; hosted reasoning models reject them

    def __init__(self, model: str | None = None, **options: Any) -> None:
        super().__init__(model, **options)
        self.base_url = (
            options.get("base_url") or os.environ.get("OPENAI_BASE_URL") or self.default_base_url
        ).rstrip("/")
        if self.api_key_env:
            self.api_key: str | None = env_key(self.api_key_env, self.name)
        else:
            self.api_key = os.environ.get("OPENAI_API_KEY")
        self.seed = int(options.get("seed", 0))
        self.max_tokens = int(options.get("max_tokens", 4096))
        self._client = options.get("http_client") or httpx.Client(timeout=float(options.get("timeout", 600)))

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": self.max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "plan_extraction", "strict": True, "schema": schema},
            },
        }
        if self.send_sampling:
            payload["temperature"] = 0
            payload["seed"] = self.seed
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            resp = self._client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"cannot reach {self.base_url} ({exc})") from exc
        if resp.status_code >= 400:
            raise ProviderError(f"{self.name} returned {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise RefusalError(str(message["refusal"]))
        if choice.get("finish_reason") == "length":
            raise TruncatedError(f"{self.name} output hit max_tokens={self.max_tokens}")
        usage = data.get("usage") or {}
        return Completion(
            text=message.get("content") or "",
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            stop_reason=choice.get("finish_reason"),
        )

    def close(self) -> None:
        self._client.close()


class OpenAIProvider(OpenAICompatibleProvider):
    name = "openai"
    is_local = False
    default_base_url = "https://api.openai.com/v1"
    api_key_env = "OPENAI_API_KEY"
    send_sampling = False


class GeminiProvider(OpenAICompatibleProvider):
    name = "gemini"
    is_local = False
    default_base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    api_key_env = "GEMINI_API_KEY"
    send_sampling = False

    def __init__(self, model: str | None = None, **options: Any) -> None:
        options.setdefault("base_url", self.default_base_url)  # ignore OPENAI_BASE_URL
        super().__init__(model, **options)
