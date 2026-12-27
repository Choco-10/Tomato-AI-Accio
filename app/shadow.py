import hashlib
import json
import logging
import time
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import ShadowComparison, Trace
from app.errors import ProviderError
from app.job_queue import enqueue_job
from app.providers import configured_providers
from app.usage import calculate_cost_inr, get_team_for_request, record_usage

logger = logging.getLogger(__name__)


def output_hash(response: dict[str, Any]) -> str:
    choices = response.get("choices") or []
    message = choices[0].get("message", {}) if choices else {}
    canonical = json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def make_shadow_job(
    *,
    team_id: str,
    primary_provider: str,
    candidate_provider: str,
    primary_model: str,
    primary_latency_ms: int,
    primary_response: dict[str, Any],
    request: dict[str, Any],
) -> dict[str, Any]:
    shadow_request = {
        key: value for key, value in request.items() if key not in {"stream", "stream_options"}
    }
    shadow_request["stream"] = False
    return {
        "team_id": team_id,
        "primary_provider": primary_provider,
        "candidate_provider": candidate_provider,
        "primary_model": primary_model,
        "primary_output_hash": output_hash(primary_response),
        "primary_latency_ms": primary_latency_ms,
        "request": shadow_request,
    }


async def enqueue_shadow_comparison(payload: dict[str, Any]) -> None:
    await enqueue_job("shadow", payload)


async def run_shadow_comparison(session: AsyncSession, payload: dict[str, Any]) -> None:
    providers = configured_providers()
    candidate_name = payload["candidate_provider"]
    candidate = providers.get(candidate_name)
    primary_name = payload["primary_provider"]
    primary_model = payload["primary_model"]
    candidate_model = candidate.model if candidate is not None else "unavailable"
    input_tokens = 0
    output_tokens = 0
    cost = Decimal("0")
    exact_match: bool | None = None
    candidate_latency_ms = 0
    candidate_started: float | None = None
    status = "error"

    try:
        team = await get_team_for_request(session, payload["team_id"])
        if candidate is None:
            raise ValueError(f"Unsupported shadow provider: {candidate_name}")
        if candidate_name == primary_name:
            raise ValueError("Shadow candidate must differ from the primary provider.")

        candidate_started = time.perf_counter()
        response = await candidate.complete(payload["request"])
        candidate_latency_ms = int((time.perf_counter() - candidate_started) * 1000)
        usage = response.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens", 0))
        output_tokens = int(usage.get("completion_tokens", 0))
        cost = calculate_cost_inr(candidate_name, input_tokens, output_tokens)
        exact_match = output_hash(response) == payload["primary_output_hash"]
        within_budget = await record_usage(session, team, input_tokens, output_tokens, cost)
        status = "success" if within_budget else "budget_exceeded"
    except HTTPException as exc:
        if candidate_started is not None:
            candidate_latency_ms = int((time.perf_counter() - candidate_started) * 1000)
        status = "budget_exceeded" if exc.status_code == 429 else "error"
        logger.info("Shadow comparison skipped: %s", type(exc).__name__)
    except (KeyError, ValueError, ProviderError) as exc:
        if candidate_started is not None:
            candidate_latency_ms = int((time.perf_counter() - candidate_started) * 1000)
        logger.warning("Shadow comparison failed: %s", type(exc).__name__)
    except SQLAlchemyError:
        logger.exception("Shadow comparison persistence failed.")
        raise

    comparison = ShadowComparison(
        id=str(uuid4()),
        team_id=payload["team_id"],
        primary_provider=primary_name,
        candidate_provider=candidate_name,
        primary_model=primary_model,
        candidate_model=candidate_model,
        exact_match=exact_match,
        primary_latency_ms=payload["primary_latency_ms"],
        candidate_latency_ms=candidate_latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_inr=cost,
        status=status,
    )
    trace = Trace(
        id=str(uuid4()),
        team_id=payload["team_id"],
        route="shadow",
        provider=candidate_name,
        model=candidate_model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_inr=cost,
        latency_ms=candidate_latency_ms,
        cache_hit=False,
        fallback=False,
        status=status,
    )
    session.add(comparison)
    session.add(trace)
    await session.commit()
