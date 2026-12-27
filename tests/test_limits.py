from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError

from app.config import Settings
from app.rate_limit import enforce_rate_limit
from app.usage import calculate_cost_inr, current_period, get_team_for_request, record_usage


class FakeRedis:
    def __init__(self, *, error: bool = False) -> None:
        self.counts = {}
        self.expirations = {}
        self.error = error

    async def incr(self, key):
        if self.error:
            raise RedisError("offline")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, ttl):
        self.expirations[key] = ttl


class FakeSession:
    def __init__(self, team) -> None:
        self.team = team

    async def scalar(self, _statement):
        return self.team


class FakeUsageSession:
    async def execute(self, _statement):
        return SimpleNamespace(
            one=lambda: (
                Decimal("1.1"),
                11,
                Decimal("1"),
                10,
            )
        )

    async def commit(self) -> None:
        return None


@pytest.mark.asyncio
async def test_per_key_rate_limit_returns_clear_429(monkeypatch) -> None:
    redis = FakeRedis()
    monkeypatch.setattr("app.rate_limit.get_redis", lambda: redis)

    await enforce_rate_limit("key-id", 1)
    with pytest.raises(HTTPException) as exc:
        await enforce_rate_limit("key-id", 1)

    assert exc.value.status_code == 429
    assert exc.value.detail["error"] == "rate_limit_exceeded"
    assert "Retry-After" in exc.value.headers


@pytest.mark.asyncio
async def test_rate_limit_backend_failure_is_not_silent(monkeypatch) -> None:
    monkeypatch.setattr("app.rate_limit.get_redis", lambda: FakeRedis(error=True))

    with pytest.raises(HTTPException) as exc:
        await enforce_rate_limit("key-id", 10)

    assert exc.value.status_code == 503
    assert exc.value.detail == "Rate-limit service is unavailable."


def test_provider_token_cost_uses_configured_per_million_rates(monkeypatch) -> None:
    settings = Settings(
        groq_input_inr_per_million=10,
        groq_output_inr_per_million=20,
    )
    monkeypatch.setattr("app.usage.get_settings", lambda: settings)

    assert calculate_cost_inr("groq", 1000, 500) == Decimal("0.020000")


@pytest.mark.asyncio
async def test_monthly_budget_blocks_requests_at_the_limit() -> None:
    team = SimpleNamespace(
        id="team-id",
        active=True,
        budget_period=current_period(),
        budget_inr=Decimal("1"),
        spent_inr=Decimal("1"),
        token_budget=0,
        tokens_used=0,
    )

    with pytest.raises(HTTPException) as exc:
        await get_team_for_request(FakeSession(team), team.id)

    assert exc.value.status_code == 429
    assert exc.value.detail["error"] == "budget_exceeded"


@pytest.mark.asyncio
async def test_usage_accounting_reports_when_provider_usage_crosses_budgets() -> None:
    team = SimpleNamespace(id="team-id")

    within_budget = await record_usage(
        FakeUsageSession(),
        team,
        input_tokens=5,
        output_tokens=3,
        cost_inr=Decimal("0.2"),
    )

    assert not within_budget
