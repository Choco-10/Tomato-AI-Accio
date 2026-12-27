from decimal import Decimal

import pytest

from app.tracing import enqueue_trace


@pytest.mark.asyncio
async def test_trace_pipeline_queues_metadata_without_prompt_content(monkeypatch) -> None:
    queued = []

    async def enqueue(job_type, payload):
        queued.append((job_type, payload))

    monkeypatch.setattr("app.tracing.enqueue_job", enqueue)

    await enqueue_trace(
        team_id="team-id",
        route="cheapest",
        provider="groq",
        model="auto",
        input_tokens=10,
        output_tokens=3,
        cost_inr=Decimal("0.01"),
        latency_ms=45,
        cache_hit=False,
        fallback=True,
        status="success",
    )

    job_type, trace = queued[0]
    assert job_type == "trace"
    assert trace["team_id"] == "team-id"
    assert trace["provider"] == "groq"
    assert trace["input_tokens"] == 10
    assert trace["fallback"] is True
    assert "messages" not in trace
    assert "prompt" not in trace
