from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.job_queue import enqueue_job


async def enqueue_trace(
    *,
    team_id: str,
    route: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cost_inr: Decimal,
    latency_ms: int,
    cache_hit: bool,
    fallback: bool,
    status: str,
) -> None:
    trace: dict[str, Any] = {
        "id": str(uuid4()),
        "team_id": team_id,
        "route": route,
        "provider": provider,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_inr": str(cost_inr),
        "latency_ms": latency_ms,
        "cache_hit": cache_hit,
        "fallback": fallback,
        "status": status,
    }
    await enqueue_job("trace", trace)
