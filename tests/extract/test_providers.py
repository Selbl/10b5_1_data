import json
from types import SimpleNamespace

import httpx
import pytest

from tenb51.extract.llm_schema import json_schema
from tenb51.extract.providers import ProviderError, RefusalError, Request, TruncatedError, get_provider
from tenb51.extract.providers.anthropic import AnthropicProvider
from tenb51.extract.providers.ollama import OllamaProvider
from tenb51.extract.providers.openai_compat import OpenAICompatibleProvider

SCHEMA = json_schema()
ANSWER = {"plans": [], "states_no_plans": True}


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_registry_rejects_unknown():
    with pytest.raises(ValueError, match="unknown provider"):
        get_provider("nope")


def test_registry_default_is_local_ollama():
    p = get_provider()
    assert p.name == "ollama" and p.is_local and "qwen3.6" in p.model


def test_ollama_sends_schema_and_deterministic_options():
    seen = {}

    def handler(request):
        if request.url.path == "/api/chat":
            seen.update(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "message": {"content": json.dumps(ANSWER)},
                    "done_reason": "stop",
                    "prompt_eval_count": 120,
                    "eval_count": 9,
                },
            )
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"details": {"quantization_level": "Q8_0"}})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen-test", "digest": "sha256:abc"}]})
        return httpx.Response(404)

    p = OllamaProvider("qwen-test", http_client=_client(handler), seed=7)
    out = p.complete("sys", "user", SCHEMA)
    assert json.loads(out.text) == ANSWER and out.input_tokens == 120
    assert seen["format"] == SCHEMA
    assert seen["options"]["temperature"] == 0 and seen["options"]["seed"] == 7
    assert seen["think"] is False and seen["stream"] is False
    info = p.info()
    assert (info.provider, info.model, info.quantization, info.model_digest) == (
        "ollama",
        "qwen-test",
        "Q8_0",
        "sha256:abc",
    )


def test_ollama_missing_model_and_truncation():
    p = OllamaProvider("missing", http_client=_client(lambda r: httpx.Response(404, text="not found")))
    with pytest.raises(ProviderError, match="ollama pull missing"):
        p.complete("s", "u", SCHEMA)
    p = OllamaProvider(
        "m",
        http_client=_client(
            lambda r: httpx.Response(200, json={"message": {"content": "{"}, "done_reason": "length"})
        ),
    )
    with pytest.raises(TruncatedError):
        p.complete("s", "u", SCHEMA)


def test_ollama_unreachable():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError, match="ollama serve"):
        OllamaProvider("m", http_client=_client(handler)).complete("s", "u", SCHEMA)


def test_openai_compatible_payload_and_errors():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(ANSWER)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    p = OpenAICompatibleProvider(
        "local-model", base_url="http://localhost:8080/v1", http_client=_client(handler)
    )
    out = p.complete("s", "u", SCHEMA)
    assert out.output_tokens == 2
    rf = seen["response_format"]
    assert (
        rf["type"] == "json_schema"
        and rf["json_schema"]["strict"] is True
        and rf["json_schema"]["schema"] == SCHEMA
    )
    assert seen["temperature"] == 0

    refuse = _client(lambda r: httpx.Response(200, json={"choices": [{"message": {"refusal": "no"}}]}))
    with pytest.raises(RefusalError):
        OpenAICompatibleProvider("m", http_client=refuse).complete("s", "u", SCHEMA)
    long = _client(
        lambda r: httpx.Response(
            200, json={"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]}
        )
    )
    with pytest.raises(TruncatedError):
        OpenAICompatibleProvider("m", http_client=long).complete("s", "u", SCHEMA)


def test_hosted_providers_need_keys_from_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        get_provider("openai", "some-model")
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        get_provider("gemini", "some-model")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    p = get_provider("openai", "some-model")
    assert p.base_url == "https://api.openai.com/v1" and p.send_sampling is False


# ----------------------------------------------------------------- anthropic


def _msg(text, stop="end_turn"):
    return SimpleNamespace(
        stop_reason=stop,
        stop_details=SimpleNamespace(category="cyber"),
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=11, output_tokens=4),
    )


class FakeBatches:
    def __init__(self, parent):
        self.parent = parent
        self.polls = 0

    def create(self, requests):
        self.requests = list(requests)
        return SimpleNamespace(id="b1", processing_status="in_progress")

    def retrieve(self, batch_id):
        self.polls += 1
        return SimpleNamespace(id=batch_id, processing_status="ended")

    def results(self, batch_id):
        first, second = self.requests
        return [
            SimpleNamespace(
                custom_id=second["custom_id"],
                result=SimpleNamespace(type="errored", error=SimpleNamespace(type="api_error")),
            ),
            SimpleNamespace(
                custom_id=first["custom_id"],
                result=SimpleNamespace(type="succeeded", message=_msg(json.dumps(ANSWER))),
            ),
        ]


class FakeAnthropic:
    def __init__(self, reply):
        self.calls = []
        self.reply = reply
        self.messages = SimpleNamespace(create=self._create, batches=FakeBatches(self))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def test_anthropic_structured_output_request():
    fake = FakeAnthropic(_msg(json.dumps(ANSWER)))
    p = AnthropicProvider(client=fake, effort="low")
    assert p.model == "claude-haiku-5-5"
    out = p.complete("sys", "user", SCHEMA)
    assert json.loads(out.text) == ANSWER and out.input_tokens == 11
    call = fake.calls[0]
    assert call["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "low"}
    assert call["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert call["messages"] == [{"role": "user", "content": "user"}]
    assert call["thinking"] == {"type": "disabled"}  # Haiku 5.5: thinking off for extraction
    assert "temperature" not in call


def test_anthropic_thinking_kept_to_the_minimum_each_model_allows():
    fake = FakeAnthropic(_msg(json.dumps(ANSWER)))
    sonnet = AnthropicProvider("claude-sonnet-5-5", client=fake)._params("s", "u", SCHEMA)
    assert sonnet["thinking"] == {"type": "between_tools"} and "effort" not in sonnet["output_config"]
    opus = AnthropicProvider("claude-opus-5-5", client=fake)._params("s", "u", SCHEMA)
    assert "thinking" not in opus and opus["output_config"]["effort"] == "low"  # cannot be turned off
    adaptive = AnthropicProvider("claude-haiku-5-5", client=fake, thinking="adaptive")._params(
        "s", "u", SCHEMA
    )
    assert "thinking" not in adaptive and "effort" not in adaptive["output_config"]


def test_anthropic_refusal_and_truncation():
    with pytest.raises(RefusalError):
        AnthropicProvider(client=FakeAnthropic(_msg("", stop="refusal"))).complete("s", "u", SCHEMA)
    with pytest.raises(TruncatedError):
        AnthropicProvider(client=FakeAnthropic(_msg("{", stop="max_tokens"))).complete("s", "u", SCHEMA)


def test_anthropic_batch_keys_results_by_custom_id():
    fake = FakeAnthropic(None)
    p = AnthropicProvider(client=fake, poll_seconds=0)
    out = p.complete_batch([Request("p0000001", "s", "u1"), Request("p0000002", "s", "u2")], SCHEMA)
    assert json.loads(out["p0000001"].text) == ANSWER
    assert isinstance(out["p0000002"], ProviderError)
    assert fake.messages.batches.requests[0]["params"]["output_config"]["format"]["schema"] == SCHEMA


def test_anthropic_needs_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider()
