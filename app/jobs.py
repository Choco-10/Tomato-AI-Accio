import logging
import re
import time
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import EvalDataset, EvalRun, PromptVersion, Team, Trace
from app.errors import ProviderError
from app.guardrails import redact_pii
from app.providers import configured_providers
from app.shadow import run_shadow_comparison
from app.usage import calculate_cost_inr, get_team_for_request, record_usage

logger = logging.getLogger(__name__)
PROMPT_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")


async def store_trace(session: AsyncSession, data: dict[str, Any]) -> None:
    statement = (
        insert(Trace)
        .values(
            id=data["id"],
            team_id=data["team_id"],
            route=data["route"],
            provider=data["provider"],
            model=data["model"],
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            cost_inr=Decimal(data.get("cost_inr", "0")),
            latency_ms=int(data.get("latency_ms", 0)),
            cache_hit=bool(data.get("cache_hit", False)),
            fallback=bool(data.get("fallback", False)),
            status=data.get("status", "success"),
        )
        .on_conflict_do_nothing(index_elements=[Trace.id])
    )
    await session.execute(statement)
    await session.commit()


def _fill_template(template: str, variables: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise ValueError(f"Missing prompt variable: {name}")
        return str(variables[name])

    return PROMPT_VARIABLE.sub(replace, template)


def _is_correct(response: str, example: dict[str, Any]) -> bool | None:
    expected_contains = example.get("expected_contains")
    expected = example.get("expected_output", example.get("expected"))
    if expected_contains is not None:
        return str(expected_contains).casefold() in response.casefold()
    if expected is not None:
        return str(expected).strip().casefold() == response.strip().casefold()
    return None


async def run_evaluation(session: AsyncSession, payload: dict[str, Any]) -> None:
    run = await session.get(EvalRun, payload["run_id"])
    dataset = await session.get(EvalDataset, payload["dataset_id"])
    team = await session.get(Team, payload["team_id"])
    if run is None or dataset is None or team is None:
        raise ValueError("Evaluation job references missing platform data.")
    if run.status == "completed":
        return
    run.status = "running"
    await session.commit()
    prompts = (
        await session.scalars(
            select(PromptVersion)
            .where(
                PromptVersion.team_id == team.id,
                PromptVersion.name == payload["prompt_name"],
            )
            .order_by(PromptVersion.version)
        )
    ).all()
    if len(prompts) < 2:
        raise ValueError("Evaluation requires at least two versions of the prompt.")

    providers = configured_providers()
    comparisons: list[dict[str, Any]] = []
    for prompt in prompts:
        for provider_name in payload["models"]:
            if provider_name not in providers:
                raise ValueError(f"Unsupported evaluation provider: {provider_name}")
            provider = providers[provider_name]
            correct = 0
            judged = 0
            total_latency = 0
            total_cost = Decimal("0")
            errors = 0
            for sample_index, example in enumerate(dataset.examples):
                started = time.perf_counter()
                latency_recorded = False
                try:
                    await get_team_for_request(session, team.id)
                    system_prompt = redact_pii(
                        _fill_template(prompt.body, example.get("variables", {}))
                    )
                    request = {
                        "model": provider.model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": redact_pii(str(example["input"]))},
                        ],
                        "temperature": 0,
                    }
                    response = await provider.complete(request)
                    elapsed = int((time.perf_counter() - started) * 1000)
                    usage = response.get("usage") or {}
                    input_tokens = int(usage.get("prompt_tokens", 0))
                    output_tokens = int(usage.get("completion_tokens", 0))
                    cost = calculate_cost_inr(provider_name, input_tokens, output_tokens)
                    total_latency += elapsed
                    latency_recorded = True
                    within_budget = await record_usage(
                        session, team, input_tokens, output_tokens, cost
                    )
                    total_cost += cost
                    await store_trace(
                        session,
                        {
                            "id": (
                                str(
                                    uuid5(
                                        NAMESPACE_URL,
                                        f"tomato-eval:{run.id}:{prompt.version}:"
                                        f"{provider_name}:{sample_index}",
                                    )
                                )
                            ),
                            "team_id": team.id,
                            "route": "eval",
                            "provider": provider_name,
                            "model": provider.model,
                            "input_tokens": input_tokens,
                            "output_tokens": output_tokens,
                            "cost_inr": str(cost),
                            "latency_ms": elapsed,
                            "cache_hit": False,
                            "fallback": False,
                            "status": "success" if within_budget else "budget_exceeded",
                        },
                    )
                    if not within_budget:
                        errors += 1
                        continue
                    content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
                    correctness = _is_correct(str(content), example)
                    if correctness is not None:
                        judged += 1
                        correct += int(correctness)
                except (KeyError, ValueError, HTTPException, ProviderError) as exc:
                    if not latency_recorded:
                        total_latency += int((time.perf_counter() - started) * 1000)
                    errors += 1
                    logger.warning("Evaluation example failed: %s", type(exc).__name__)
                except SQLAlchemyError:
                    errors += 1
                    logger.exception("Evaluation persistence failed.")
                    raise

            comparisons.append(
                {
                    "prompt_version": prompt.version,
                    "provider": provider_name,
                    "model": provider.model,
                    "accuracy": correct / judged if judged else None,
                    "judged_examples": judged,
                    "latency_ms_avg": total_latency / len(dataset.examples),
                    "cost_inr": float(total_cost),
                    "errors": errors,
                }
            )
    run.status = "completed"
    run.results = {
        "prompt_name": payload["prompt_name"],
        "comparisons": comparisons,
    }
    await session.commit()


async def process_job(session: AsyncSession, message: dict[str, Any]) -> None:
    job_type = message.get("type")
    payload = message.get("payload", {})
    if job_type == "trace":
        await store_trace(session, payload)
    elif job_type == "eval":
        try:
            await run_evaluation(session, payload)
        except ValueError as exc:
            run = await session.get(EvalRun, payload.get("run_id"))
            if run is not None:
                run.status = "failed"
                run.results = {"error": str(exc)}
                await session.commit()
    elif job_type == "shadow":
        await run_shadow_comparison(session, payload)
    else:
        raise ValueError(f"Unsupported job type: {job_type}")
