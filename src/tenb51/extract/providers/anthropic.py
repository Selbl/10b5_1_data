"""Claude through the Anthropic API, with structured outputs and Message Batches."""

from __future__ import annotations

import time
from typing import Any

from tenb51.extract.budget import Usage
from tenb51.extract.providers.base import (
    Completion,
    Provider,
    ProviderError,
    RefusalError,
    Request,
    TruncatedError,
    env_key,
)

DEFAULT_MODEL = "claude-haiku-5-5"

# Extraction needs no reasoning, so thinking is kept to the least each model allows:
# off where it can be turned off, otherwise adaptive at low effort. Thinking is billed as output.
THINKING_OFF = {
    "claude-haiku-5-5": {"type": "disabled"},  # accepted at effort high or below
    "claude-sonnet-5-5": {"type": "between_tools"},  # Sonnet 5.5's "off"; no tools here
}
LOW_EFFORT_DEFAULT = "low"  # models whose thinking cannot be turned off (Opus 5.5, Fable)


def _import_sdk() -> Any:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on install
        raise ProviderError("install the extra: pip install 'tenb51[anthropic]'") from exc
    return anthropic


class AnthropicProvider(Provider):
    name = "anthropic"
    default_model = DEFAULT_MODEL
    supports_batch = True

    def __init__(self, model: str | None = None, **options: Any) -> None:
        super().__init__(model, **options)
        self.max_tokens = int(options.get("max_tokens", 4096))
        self.thinking = options.get("thinking", "min")  # "min" or "adaptive"
        off = THINKING_OFF.get(self.model) if self.thinking == "min" else None
        self._thinking = off
        # effort: as given; with thinking kept to a minimum and no way to turn it off, low
        self.effort = options.get("effort") or (
            LOW_EFFORT_DEFAULT if self.thinking == "min" and not off else None
        )
        self.poll_seconds = float(options.get("poll_seconds", 60))
        self.poll_retries = int(options.get("poll_retries", 30))
        self.billed = Usage()  # every billed message this provider has received
        self.last_batch_id: str | None = None
        self._sdk = _import_sdk()
        if options.get("client") is not None:
            self._client = options["client"]
        else:
            self._client = self._sdk.Anthropic(api_key=env_key("ANTHROPIC_API_KEY", self.name))

    def _params(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self.effort:
            output_config["effort"] = self.effort
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # the system prompt is the same for every passage: cache it (best effort in a batch)
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
        }
        if self._thinking:
            params["thinking"] = self._thinking
        return params

    def _to_completion(self, message: Any) -> Completion:
        usage = getattr(message, "usage", None)
        if usage is not None:  # refusals and truncated answers are billed too
            self.billed = self.billed + Usage.from_api(usage)
        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            raise RefusalError(f"Claude declined: {getattr(details, 'category', None)}")
        if message.stop_reason == "max_tokens":
            raise TruncatedError(f"Claude output hit max_tokens={self.max_tokens}")
        text = "".join(b.text for b in message.content if getattr(b, "type", None) == "text")
        return Completion(
            text=text,
            # billed input: uncached + cache writes + cache reads
            input_tokens=sum(
                getattr(usage, k, 0) or 0
                for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            )
            if usage is not None
            else None,
            output_tokens=getattr(usage, "output_tokens", None),
            stop_reason=message.stop_reason,
        )

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        sdk = self._sdk
        try:
            message = self._client.messages.create(**self._params(system, user, schema))
        except sdk.BadRequestError as exc:
            raise ProviderError(f"Anthropic rejected the request: {exc}") from exc
        except sdk.RateLimitError as exc:
            raise ProviderError("Anthropic rate limit; retry later or use --batch") from exc
        except sdk.APIStatusError as exc:
            raise ProviderError(f"Anthropic API error {exc.status_code}: {exc}") from exc
        except sdk.APIConnectionError as exc:
            raise ProviderError(f"cannot reach the Anthropic API: {exc}") from exc
        return self._to_completion(message)

    def complete_batch(
        self, requests: list[Request], schema: dict[str, Any]
    ) -> dict[str, Completion | ProviderError]:
        """Message Batches: half price, results within 24 hours."""
        if not requests:
            return {}
        batch = self._client.messages.batches.create(
            requests=[
                {"custom_id": r.custom_id, "params": self._params(r.system, r.user, schema)} for r in requests
            ]
        )
        self.last_batch_id = batch.id
        while batch.processing_status != "ended":
            time.sleep(self.poll_seconds)
            batch = self._retry(self._client.messages.batches.retrieve, batch.id)
        out: dict[str, Completion | ProviderError] = {}
        for entry in self._retry(lambda b: list(self._client.messages.batches.results(b)), batch.id):
            result = entry.result
            if result.type == "succeeded":
                try:
                    out[entry.custom_id] = self._to_completion(result.message)
                except ProviderError as exc:
                    out[entry.custom_id] = exc
            else:
                detail = getattr(getattr(result, "error", None), "type", "")
                out[entry.custom_id] = ProviderError(f"batch request {result.type} {detail}".strip())
        return out

    def _retry(self, fn: Any, *args: Any) -> Any:
        """A submitted batch is billed whether or not we read it: keep trying to read it."""
        sdk = self._sdk
        for attempt in range(self.poll_retries):
            try:
                return fn(*args)
            except (sdk.APIConnectionError, sdk.InternalServerError, sdk.RateLimitError):
                if attempt == self.poll_retries - 1:
                    raise
                time.sleep(max(self.poll_seconds, 1) * min(attempt + 1, 10))
        return None  # pragma: no cover
