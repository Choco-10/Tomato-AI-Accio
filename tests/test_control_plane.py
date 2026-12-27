from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.control_plane import shadow_report


class FakeSession:
    def __init__(self, rows) -> None:
        self.rows = rows

    async def scalars(self, _query):
        return SimpleNamespace(all=lambda: self.rows)


def comparison(*, match, status="success", cost="0.25"):
    return SimpleNamespace(
        team_id="team-id",
        primary_provider="groq",
        candidate_provider="openrouter",
        primary_model="primary",
        candidate_model="candidate",
        exact_match=match,
        primary_latency_ms=30,
        candidate_latency_ms=45,
        input_tokens=10,
        output_tokens=4,
        cost_inr=Decimal(cost),
        status=status,
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_shadow_report_returns_summary_without_prompt_or_output_content() -> None:
    rows = [comparison(match=True), comparison(match=False), comparison(match=None, status="error")]

    result = await shadow_report(None, FakeSession(rows))

    assert result["summary"]["comparisons"] == 3
    assert result["summary"]["successful"] == 2
    assert result["summary"]["errors"] == 1
    assert result["summary"]["agreement_rate"] == 0.5
    assert result["summary"]["candidate_cost_inr"] == 0.75
    assert len(result["comparisons"]) == 3
    assert "messages" not in str(result)
    assert "content" not in str(result)


@pytest.mark.asyncio
async def test_shadow_report_rejects_unbounded_limits() -> None:
    with pytest.raises(HTTPException) as exc:
        await shadow_report(None, FakeSession([]), limit=0)

    assert exc.value.status_code == 422
