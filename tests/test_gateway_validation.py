from types import SimpleNamespace

import pytest

from app.errors import SchemaRepairError
from app.gateway import _complete_and_validate
from app.guardrails import validate_json_schema


def response(content: str, input_tokens: int = 4) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": input_tokens, "completion_tokens": 2},
    }


class FakeRouter:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.payloads = []

    async def complete(self, payload, _policy, _model, _chaos):
        self.payloads.append(payload)
        return next(self.responses), "groq", False, 2


@pytest.mark.asyncio
async def test_invalid_json_schema_output_gets_one_redacted_repair_retry() -> None:
    router = FakeRouter([response('{"email":"person@example.com"}'), response('{"email":"ok"}')])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(provider_router=router)))
    team = SimpleNamespace(routing_policy="cheapest")
    payload = {
        "model": "auto",
        "messages": [{"role": "user", "content": "Give a short answer"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "schema": {
                    "type": "object",
                    "properties": {"email": {"type": "string", "enum": ["ok"]}},
                    "required": ["email"],
                }
            },
        },
    }

    result, provider, fallback, usage = await _complete_and_validate(request, payload, team, None)

    assert provider == "groq"
    assert not fallback
    assert len(usage) == 2
    assert result["choices"][0]["message"]["content"] == '{"email":"ok"}'
    repair_messages = router.payloads[1]["messages"]
    assert "person@example.com" not in str(repair_messages)
    assert "[EMAIL_REDACTED]" in repair_messages[-2]["content"]
    validate_json_schema(
        result["choices"][0]["message"]["content"],
        payload["response_format"]["json_schema"]["schema"],
    )


@pytest.mark.asyncio
async def test_schema_repair_failure_preserves_attempt_usage() -> None:
    router = FakeRouter([response("not-json"), response("still-not-json")])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(provider_router=router)))
    payload = {
        "model": "auto",
        "messages": [{"role": "user", "content": "Return JSON"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"schema": {"type": "object"}},
        },
    }

    with pytest.raises(SchemaRepairError) as exc:
        await _complete_and_validate(
            request, payload, SimpleNamespace(routing_policy="cheapest"), None
        )

    assert len(exc.value.usage_records) == 2
