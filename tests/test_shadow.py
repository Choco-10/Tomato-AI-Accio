from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.errors import ProviderError
from app.shadow import make_shadow_job, output_hash, run_shadow_comparison


class FakeSession:
    def __init__(self) -> None:
        self.records = []
        self.commits = 0

    def add(self, record) -> None:
        self.records.append(record)

    async def commit(self) -> None:
        self.commits += 1


class FakeProvider:
    model = "candidate-model"

    def __init__(self, *, response=None, error=None) -> None:
        self.response = response
        self.error = error
        self.calls = 0

    async def complete(self, _payload):
        self.calls += 1
        if self.error:
            raise self.error
        return self.response


def provider_response(content: str) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }


def shadow_payload(primary_hash: str) -> dict:
    return {
        "team_id": "team-id",
        "primary_provider": "groq",
        "candidate_provider": "openrouter",
        "primary_model": "primary-model",
        "primary_output_hash": primary_hash,
        "primary_latency_ms": 42,
        "request": {"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    }


def test_shadow_job_contains_redacted_request_but_not_primary_output() -> None:
    response = provider_response("private answer")
    job = make_shadow_job(
        team_id="team-id",
        primary_provider="groq",
        candidate_provider="openrouter",
        primary_model="primary-model",
        primary_latency_ms=42,
        primary_response=response,
        request={
            "model": "auto",
            "messages": [{"role": "user", "content": "email [EMAIL_REDACTED]"}],
            "stream": True,
            "stream_options": {"include_usage": True},
        },
    )

    assert job["request"]["stream"] is False
    assert "stream_options" not in job["request"]
    assert job["request"]["messages"][0]["content"] == "email [EMAIL_REDACTED]"
    assert job["primary_output_hash"] == output_hash(response)
    assert "private answer" not in str(job)


@pytest.mark.asyncio
async def test_shadow_job_records_agreement_usage_and_trace(monkeypatch) -> None:
    candidate = FakeProvider(response=provider_response("same answer"))
    session = FakeSession()
    team = SimpleNamespace(id="team-id")

    async def get_team(_session, _team_id):
        return team

    async def record_usage(_session, _team, input_tokens, output_tokens, cost):
        assert (input_tokens, output_tokens) == (5, 3)
        assert cost == Decimal("0")
        return True

    monkeypatch.setattr("app.shadow.configured_providers", lambda: {"openrouter": candidate})
    monkeypatch.setattr("app.shadow.get_team_for_request", get_team)
    monkeypatch.setattr("app.shadow.record_usage", record_usage)
    monkeypatch.setattr(
        "app.shadow.calculate_cost_inr",
        lambda *_args: Decimal("0"),
    )

    primary = provider_response("same answer")
    await run_shadow_comparison(session, shadow_payload(output_hash(primary)))

    comparison, trace = session.records
    assert candidate.calls == 1
    assert comparison.exact_match is True
    assert comparison.status == "success"
    assert comparison.primary_latency_ms == 42
    assert comparison.candidate_model == "candidate-model"
    assert comparison.input_tokens == 5
    assert comparison.output_tokens == 3
    assert trace.route == "shadow"
    assert trace.provider == "openrouter"
    assert session.commits == 1
    assert "hello" not in str(comparison)


@pytest.mark.asyncio
async def test_shadow_provider_failure_is_reported_without_failing_job(monkeypatch) -> None:
    candidate = FakeProvider(error=ProviderError("unavailable", 503))
    session = FakeSession()

    async def get_team(_session, _team_id):
        return SimpleNamespace(id="team-id")

    monkeypatch.setattr("app.shadow.configured_providers", lambda: {"openrouter": candidate})
    monkeypatch.setattr("app.shadow.get_team_for_request", get_team)

    await run_shadow_comparison(session, shadow_payload("unused"))

    comparison, trace = session.records
    assert candidate.calls == 1
    assert comparison.status == "error"
    assert comparison.exact_match is None
    assert comparison.cost_inr == Decimal("0")
    assert trace.status == "error"


@pytest.mark.asyncio
async def test_shadow_job_skips_provider_when_team_budget_is_exhausted(monkeypatch) -> None:
    candidate = FakeProvider(response=provider_response("answer"))
    session = FakeSession()

    async def team_over_budget(_session, _team_id):
        raise HTTPException(status_code=429, detail="budget exceeded")

    monkeypatch.setattr("app.shadow.configured_providers", lambda: {"openrouter": candidate})
    monkeypatch.setattr("app.shadow.get_team_for_request", team_over_budget)

    await run_shadow_comparison(session, shadow_payload("unused"))

    comparison, trace = session.records
    assert candidate.calls == 0
    assert comparison.status == "budget_exceeded"
    assert trace.status == "budget_exceeded"
