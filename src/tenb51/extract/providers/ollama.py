"""Local models served by Ollama (0.19+ uses the MLX runner on Apple Silicon)."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from tenb51.extract.providers.base import Completion, ModelInfo, Provider, ProviderError, TruncatedError

# Qwen 3.6 35B-A3B at 8-bit. Check the exact tag with `ollama list` after
# `ollama pull`; override with --model if your tag differs.
DEFAULT_MODEL = "qwen3.6:35b-a3b-q8_0"


class OllamaProvider(Provider):
    name = "ollama"
    default_model = DEFAULT_MODEL
    is_local = True

    def __init__(self, model: str | None = None, **options: Any) -> None:
        super().__init__(model, **options)
        host = options.get("base_url") or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
        if not host.startswith("http"):
            host = f"http://{host}"
        self.base_url = host.rstrip("/")
        self.seed = int(options.get("seed", 0))
        self.num_ctx = int(options.get("num_ctx", 16384))
        # Qwen 3.x thinks before answering unless told not to; extraction does not need it.
        self.think = bool(options.get("think", False))
        self._client = options.get("http_client") or httpx.Client(timeout=float(options.get("timeout", 600)))
        self._info: ModelInfo | None = None

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = self._client.post(f"{self.base_url}{path}", json=payload)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"cannot reach Ollama at {self.base_url} ({exc}); is `ollama serve` running?"
            ) from exc
        if resp.status_code == 404 and path == "/api/chat":
            raise ProviderError(f"Ollama has no model {self.model!r}; run `ollama pull {self.model}`")
        if resp.status_code >= 400:
            raise ProviderError(f"Ollama {path} returned {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        data = self._post(
            "/api/chat",
            {
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "format": schema,
                "stream": False,
                "think": self.think,
                "options": {"temperature": 0, "seed": self.seed, "num_ctx": self.num_ctx},
            },
        )
        text = (data.get("message") or {}).get("content", "")
        if data.get("done_reason") == "length":
            raise TruncatedError("Ollama output hit the length limit; raise num_ctx")
        return Completion(
            text=text,
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            stop_reason=data.get("done_reason"),
        )

    def info(self) -> ModelInfo:
        if self._info is None:
            quant = digest = None
            try:
                show = self._post("/api/show", {"model": self.model})
                quant = (show.get("details") or {}).get("quantization_level")
                tags = self._client.get(f"{self.base_url}/api/tags").json()
                for m in tags.get("models", []):
                    if m.get("name") == self.model or m.get("model") == self.model:
                        digest = m.get("digest")
            except (ProviderError, httpx.HTTPError, json.JSONDecodeError):
                pass
            self._info = ModelInfo(self.name, self.model, self.options.get("quantization") or quant, digest)
        return self._info

    def close(self) -> None:
        self._client.close()
