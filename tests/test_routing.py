import time

import pytest

from app.config import Settings
from app.errors import ProviderError
from app.providers import LLMProvider, configured_providers
from app.routing import ProviderRouter
from app.semantic_cache import _cache_text, cacheable_request


class FakeProvider:
    def __init__(self, name: str, *, fails: bool = False) -> None:
        self.name = name
        self.model = f"{name}-model"
        self.fails = fails
        self.calls = 0

    async def complete(self, payload):
        self.calls += 1
        if self.fails:
            raise ProviderError(f"{self.name} unavailable", 503, True)
        return {
            "model": self.model,
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }


class StatusProvider:
    model = "status-model"

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.calls = 0

    async def complete(self, _payload):
        self.calls += 1
        raise ProviderError("temporary upstream failure", self.status_code, True)


@pytest.mark.asyncio
async def test_chaos_failure_falls_back_to_second_provider() -> None:
    first = FakeProvider("groq")
    second = FakeProvider("openrouter")
    router = ProviderRouter({"groq": first, "openrouter": second})

    response, provider, fallback, _ = await router.complete(
        {"model": "auto", "messages": []}, "cheapest", "auto", "groq"
    )

    assert provider == "openrouter"
    assert fallback
    assert response["choices"][0]["message"]["content"] == "ok"
    assert first.calls == 0
    assert second.calls == 1


@pytest.mark.asyncio
async def test_retryable_429_falls_back_after_two_attempts(monkeypatch) -> None:
    async def no_wait(_attempt):
        return None

    monkeypatch.setattr("app.routing.retry_pause", no_wait)
    limited = StatusProvider(429)
    backup = FakeProvider("openrouter")
    router = ProviderRouter({"groq": limited, "openrouter": backup})

    _, provider, fallback, _ = await router.complete(
        {"model": "auto", "messages": []}, "cheapest", "auto", None
    )

    assert provider == "openrouter"
    assert fallback
    assert limited.calls == 2
    assert backup.calls == 1


@pytest.mark.asyncio
async def test_unknown_model_uses_team_routing_policy() -> None:
    groq = FakeProvider("groq")
    openrouter = FakeProvider("openrouter")
    router = ProviderRouter({"groq": groq, "openrouter": openrouter})
    router.circuits["groq"].latency_ms = 800
    router.circuits["openrouter"].latency_ms = 20

    _, provider, fallback, _ = await router.complete(
        {"model": "vendor-model-not-known-here", "messages": []},
        "fastest",
        "vendor-model-not-known-here",
        None,
    )

    assert provider == "openrouter"
    assert not fallback
    assert openrouter.calls == 1
    assert groq.calls == 0


@pytest.mark.asyncio
async def test_circuit_opens_after_repeated_failures_and_closes_after_cooldown(
    monkeypatch,
) -> None:
    async def no_wait(_attempt):
        return None

    monkeypatch.setattr("app.routing.retry_pause", no_wait)
    first = FakeProvider("groq", fails=True)
    second = FakeProvider("openrouter")
    router = ProviderRouter({"groq": first, "openrouter": second})

    for _ in range(3):
        await router.complete({"messages": []}, "cheapest", "auto", None)
    assert await router.circuits["groq"].is_open()
    assert first.calls == 6

    router.circuits["groq"].opened_until = time.monotonic() - 1
    assert not await router.circuits["groq"].is_open()
    assert router.circuits["groq"].failures == 0


def test_provider_replaces_untrusted_model_name_with_configured_route_model() -> None:
    provider = LLMProvider("groq", "https://example.test/v1", "secret", "free-model")

    request = provider.prepare({"model": "some-unknown-paid-model", "messages": []})

    assert request["model"] == "free-model"


def test_provider_error_decoder_handles_non_object_json() -> None:
    message = LLMProvider._error_message(b'[{"message":"provider unavailable"}]')

    assert "provider unavailable" in message


def test_semantic_cache_excludes_personalized_or_streaming_requests() -> None:
    basic = {"messages": [{"role": "user", "content": "What are your hours?"}]}

    assert cacheable_request(basic, pii_was_redacted=False)
    assert not cacheable_request(basic, pii_was_redacted=True)
    assert not cacheable_request({**basic, "stream": True}, pii_was_redacted=False)
    assert not cacheable_request({**basic, "tools": [{"type": "function"}]}, pii_was_redacted=False)


def test_semantic_cache_namespace_includes_team_and_model() -> None:
    message = "What are your hours?"

    assert _cache_text("team-a", "model-a", message) != _cache_text("team-b", "model-a", message)
    assert _cache_text("team-a", "model-a", message) != _cache_text("team-a", "model-b", message)


def test_configured_chat_providers_use_groq_and_openrouter() -> None:
    providers = configured_providers(
        Settings(groq_api_key="groq-test-key", openrouter_api_key="router-test-key")
    )

    assert list(providers) == ["groq", "openrouter"]
    assert providers["groq"].base_url == "https://api.groq.com/openai/v1"
    assert providers["groq"].model == "openai/gpt-oss-120b"
    assert providers["groq"].headers()["Authorization"] == "Bearer groq-test-key"
