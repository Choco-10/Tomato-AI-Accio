import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TeamAuth, require_team
from app.config import get_settings
from app.database import get_session
from app.db_models import Team
from app.errors import ProviderError, SchemaRepairError
from app.guardrails import (
    enforce_blocked_topics,
    redact_messages,
    redact_pii,
    validate_json_schema,
    validate_schema_definition,
)
from app.job_queue import QueueError
from app.rate_limit import enforce_rate_limit
from app.schemas import ChatCompletionRequest
from app.semantic_cache import (
    cache_hit_rate,
    cacheable_request,
    find_cached_response,
    record_cache_metric,
    store_cached_response,
)
from app.shadow import enqueue_shadow_comparison, make_shadow_job
from app.tracing import enqueue_trace
from app.usage import calculate_cost_inr, get_team_for_request, record_usage

logger = logging.getLogger(__name__)
router = APIRouter()
TeamDep = Annotated[TeamAuth, Depends(require_team)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _tokens(response: dict[str, Any]) -> tuple[int, int]:
    usage = response.get("usage") or {}
    return int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))


def _content(response: dict[str, Any]) -> str:
    choices = response.get("choices") or []
    if not choices:
        return ""
    value = choices[0].get("message", {}).get("content", "")
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=True)


def _schema_from(payload: dict[str, Any]) -> dict[str, Any] | None:
    response_format = payload.get("response_format") or {}
    if response_format.get("type") != "json_schema":
        return None
    schema = response_format.get("json_schema", {}).get("schema")
    return schema if isinstance(schema, dict) else None


def _api_error(
    error: Exception | str,
    status_code: int = 502,
    background_tasks: BackgroundTasks | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": str(error), "type": "gateway_error"}},
        background=background_tasks,
    )


def _stream_from_completion(response: dict[str, Any]) -> AsyncIterator[str]:
    async def generate() -> AsyncIterator[str]:
        message = response["choices"][0]["message"]
        chunk = {
            "id": response.get("id", "chatcmpl-tomato"),
            "object": "chat.completion.chunk",
            "created": response.get("created", int(time.time())),
            "model": response.get("model", "auto"),
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": message.get("content", "")},
                    "finish_reason": None,
                }
            ],
        }
        yield f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n"
        ending = dict(chunk)
        ending["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        yield f"data: {json.dumps(ending, separators=(',', ':'))}\n\n"
        usage = response.get("usage")
        if usage:
            final = dict(chunk)
            final["choices"] = []
            final["usage"] = usage
            yield f"data: {json.dumps(final, separators=(',', ':'))}\n\n"
        yield "data: [DONE]\n\n"

    return generate()


async def _complete_and_validate(
    request: Request,
    payload: dict[str, Any],
    team: Team,
    fail_provider: str | None,
) -> tuple[dict[str, Any], str, bool, list[tuple[str, int, int]]]:
    router_state = request.app.state.provider_router
    response, provider_name, fallback, _ = await router_state.complete(
        payload, team.routing_policy, payload["model"], fail_provider
    )
    usage_records = [(provider_name, *_tokens(response))]
    schema = _schema_from(payload)
    if schema is None:
        return response, provider_name, fallback, usage_records

    try:
        validate_json_schema(_content(response), schema)
        return response, provider_name, fallback, usage_records
    except ValueError:
        repair_payload = dict(payload)
        repair_payload["messages"] = [
            *payload["messages"],
            {"role": "assistant", "content": redact_pii(_content(response))},
            {
                "role": "system",
                "content": "Your previous response did not satisfy the required JSON Schema. "
                "Return corrected JSON only.",
            },
        ]
        try:
            repaired, repair_provider, used_fallback, _ = await router_state.complete(
                repair_payload, team.routing_policy, payload["model"], fail_provider
            )
        except ProviderError as exc:
            raise SchemaRepairError(usage_records, provider_name, fallback) from exc
        usage_records.append((repair_provider, *_tokens(repaired)))
        try:
            validate_json_schema(_content(repaired), schema)
        except ValueError as exc:
            raise SchemaRepairError(
                usage_records, repair_provider, fallback or used_fallback
            ) from exc
        return repaired, repair_provider, fallback or used_fallback, usage_records


async def _record_usage(
    session: AsyncSession,
    team: Team,
    usage_records: list[tuple[str, int, int]],
) -> tuple[int, int, Decimal, bool]:
    input_tokens = sum(item[1] for item in usage_records)
    output_tokens = sum(item[2] for item in usage_records)
    cost = sum(
        (
            calculate_cost_inr(provider, prompt_tokens, completion_tokens)
            for provider, prompt_tokens, completion_tokens in usage_records
        ),
        start=Decimal("0"),
    )
    within_budget = await record_usage(session, team, input_tokens, output_tokens, cost)
    return input_tokens, output_tokens, cost, within_budget


def _queue_trace(background_tasks: BackgroundTasks, **fields: Any) -> None:
    background_tasks.add_task(_enqueue_trace_safely, **fields)


async def _enqueue_trace_safely(**fields: Any) -> None:
    try:
        await enqueue_trace(**fields)
    except QueueError:
        logger.exception("Could not enqueue request trace.")


async def _enqueue_shadow_safely(payload: dict[str, Any]) -> None:
    try:
        await enqueue_shadow_comparison(payload)
    except QueueError:
        logger.exception("Could not enqueue shadow comparison.")


def _queue_failure_trace(
    background_tasks: BackgroundTasks,
    team: Team,
    model: str,
    started: float,
    status: str,
    provider: str = "unavailable",
    fallback: bool = False,
) -> None:
    _queue_trace(
        background_tasks,
        team_id=team.id,
        route=team.routing_policy,
        provider=provider,
        model=model,
        input_tokens=0,
        output_tokens=0,
        cost_inr=Decimal("0"),
        latency_ms=int((time.perf_counter() - started) * 1000),
        cache_hit=False,
        fallback=fallback,
        status=status,
    )


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    auth: TeamDep,
    session: SessionDep,
    chaos: Annotated[str | None, Header(alias="X-Tomato-Chaos")] = None,
    shadow_provider: Annotated[str | None, Header(alias="X-Tomato-Shadow-Provider")] = None,
) -> Any:
    db = session
    started = time.perf_counter()
    try:
        await enforce_rate_limit(auth.api_key.id, auth.api_key.rpm)
        team = await get_team_for_request(db, auth.team.id)
    except HTTPException as exc:
        if exc.status_code != 429:
            raise
        _queue_failure_trace(
            background_tasks,
            auth.team,
            body.model,
            started,
            "rate_or_budget_limited",
        )
        return _api_error(str(exc.detail), exc.status_code, background_tasks)
    await db.commit()
    original_payload = body.model_dump(exclude_none=True)
    redacted_messages, pii_was_redacted = redact_messages(original_payload["messages"])
    payload = {**original_payload, "messages": redacted_messages}
    try:
        enforce_blocked_topics(redacted_messages, team.blocked_topics or [])
    except ValueError as exc:
        _queue_failure_trace(background_tasks, team, body.model, started, "blocked_topic")
        return _api_error(exc, 400, background_tasks)

    requested_model = body.model
    candidate_provider = shadow_provider.strip().casefold() if shadow_provider else None
    if candidate_provider and candidate_provider not in request.app.state.provider_router.providers:
        return _api_error(
            ValueError("Unknown provider in X-Tomato-Shadow-Provider header."),
            400,
            background_tasks,
        )
    if (payload.get("response_format") or {}).get("type") == "json_schema":
        schema = _schema_from(payload)
        if schema is None:
            _queue_failure_trace(background_tasks, team, body.model, started, "schema_invalid")
            return _api_error(
                ValueError("A JSON Schema is required for this response format."),
                400,
                background_tasks,
            )
        try:
            validate_schema_definition(schema)
        except ValueError as exc:
            _queue_failure_trace(background_tasks, team, body.model, started, "schema_invalid")
            return _api_error(exc, 400, background_tasks)
    cache_model = ":".join(
        [
            requested_model,
            team.routing_policy,
            get_settings().groq_model,
            get_settings().openrouter_model,
        ]
    )
    cache_allowed = cacheable_request(payload, pii_was_redacted)
    query_embedding: list[float] | None = None
    if cache_allowed:
        try:
            cached, query_embedding = await find_cached_response(
                db, team.id, cache_model, redacted_messages[0]["content"]
            )
        except SQLAlchemyError:
            logger.exception("Semantic cache lookup failed; continuing without a cache hit.")
            await db.rollback()
            cached = None
        await record_cache_metric(team.id, cached is not None)
        if cached is not None:
            await db.commit()
            cached_response = dict(cached)
            cached_response["model"] = requested_model
            cached_response["usage"] = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            elapsed = int((time.perf_counter() - started) * 1000)
            _queue_trace(
                background_tasks,
                team_id=team.id,
                route=team.routing_policy,
                provider="semantic_cache",
                model=requested_model,
                input_tokens=0,
                output_tokens=0,
                cost_inr=Decimal("0"),
                latency_ms=elapsed,
                cache_hit=True,
                fallback=False,
                status="success",
            )
            if body.stream:
                return StreamingResponse(
                    _stream_from_completion(cached_response),
                    media_type="text/event-stream",
                    background=background_tasks,
                )
            return JSONResponse(cached_response, background=background_tasks)
        await db.commit()

    fail_provider = None
    if chaos and chaos.startswith("fail-provider="):
        fail_provider = chaos.partition("=")[2].strip().casefold()
        if fail_provider not in request.app.state.provider_router.providers:
            _queue_failure_trace(
                background_tasks, team, body.model, started, "invalid_chaos_header"
            )
            return _api_error(
                ValueError("Unknown provider in X-Tomato-Chaos header."),
                400,
                background_tasks,
            )

    if body.stream and _schema_from(payload) is None:
        stream_payload = {**payload, "stream": True}
        options = dict(stream_payload.get("stream_options") or {})
        options["include_usage"] = True
        stream_payload["stream_options"] = options
        stream_provider_started = time.perf_counter()
        try:
            (
                manager,
                upstream,
                provider_name,
                fallback,
            ) = await request.app.state.provider_router.open_stream(
                stream_payload,
                team.routing_policy,
                requested_model,
                fail_provider,
            )
        except ProviderError as exc:
            _queue_failure_trace(
                background_tasks,
                team,
                body.model,
                started,
                "error",
                fallback=exc.fallback,
            )
            return _api_error(exc, exc.status_code, background_tasks)

        async def relay() -> AsyncIterator[str]:
            input_tokens = 0
            output_tokens = 0
            status = "success"
            streamed_content: list[str] = []
            stream_has_tool_calls = False
            event_lines: list[str] = []
            try:
                async for line in upstream.aiter_lines():
                    if line.startswith("data:") and line[5:].strip() != "[DONE]":
                        try:
                            part = json.loads(line[5:].strip())
                            if part.get("usage"):
                                input_tokens, output_tokens = _tokens(part)
                            if part.get("error"):
                                status = "error"
                            for choice in part.get("choices", []):
                                delta = choice.get("delta") or {}
                                content = delta.get("content")
                                if isinstance(content, str):
                                    streamed_content.append(content)
                                stream_has_tool_calls = stream_has_tool_calls or bool(
                                    delta.get("tool_calls")
                                )
                        except (ValueError, TypeError):
                            pass
                    if line:
                        event_lines.append(line)
                    elif event_lines:
                        yield "\n".join(event_lines) + "\n\n"
                        event_lines.clear()
                    else:
                        yield "\n"
                if event_lines:
                    yield "\n".join(event_lines) + "\n\n"
            except asyncio.CancelledError:
                status = "cancelled"
                raise
            except httpx.HTTPError:
                status = "error"
                await request.app.state.provider_router.circuits[provider_name].record_failure()
                logger.exception("Provider stream failed after response headers were sent.")
                yield (
                    "data: "
                    + json.dumps(
                        {"error": {"message": "Provider stream failed.", "type": "provider_error"}},
                        separators=(",", ":"),
                    )
                    + "\n\n"
                )
            finally:
                request_latency_ms = int((time.perf_counter() - started) * 1000)
                primary_latency_ms = int((time.perf_counter() - stream_provider_started) * 1000)
                try:
                    await manager.__aexit__(None, None, None)
                except httpx.HTTPError:
                    status = "error"
                    logger.exception("Provider stream cleanup failed.")
                cost = calculate_cost_inr(provider_name, input_tokens, output_tokens)
                try:
                    await _record_usage(db, team, [(provider_name, input_tokens, output_tokens)])
                except SQLAlchemyError:
                    logger.exception("Could not account streamed provider usage.")
                background_tasks.add_task(
                    _enqueue_trace_safely,
                    team_id=team.id,
                    route=team.routing_policy,
                    provider=provider_name,
                    model=requested_model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_inr=cost,
                    latency_ms=request_latency_ms,
                    cache_hit=False,
                    fallback=fallback,
                    status=status,
                )
                if (
                    candidate_provider
                    and candidate_provider != provider_name
                    and status == "success"
                    and not stream_has_tool_calls
                ):
                    shadow_response = {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "".join(streamed_content),
                                }
                            }
                        ]
                    }
                    primary_model = request.app.state.provider_router.providers[provider_name].model
                    background_tasks.add_task(
                        _enqueue_shadow_safely,
                        make_shadow_job(
                            team_id=team.id,
                            primary_provider=provider_name,
                            candidate_provider=candidate_provider,
                            primary_model=primary_model,
                            primary_latency_ms=primary_latency_ms,
                            primary_response=shadow_response,
                            request=payload,
                        ),
                    )

        return StreamingResponse(
            relay(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            background=background_tasks,
        )

    primary_started = time.perf_counter()
    try:
        payload["stream"] = False
        response, provider_name, fallback, usage_records = await _complete_and_validate(
            request, payload, team, fail_provider
        )
    except SchemaRepairError as exc:
        input_tokens, output_tokens, cost, within_budget = await _record_usage(
            db, team, exc.usage_records
        )
        _queue_trace(
            background_tasks,
            team_id=team.id,
            route=team.routing_policy,
            provider=exc.provider,
            model=requested_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_inr=cost,
            latency_ms=int((time.perf_counter() - started) * 1000),
            cache_hit=False,
            fallback=exc.fallback,
            status="schema_validation_error" if within_budget else "budget_exceeded",
        )
        return _api_error(exc, 502 if within_budget else 429, background_tasks)
    except ProviderError as exc:
        _queue_failure_trace(
            background_tasks,
            team,
            requested_model,
            started,
            "error",
            fallback=exc.fallback,
        )
        return _api_error(exc, exc.status_code, background_tasks)

    primary_latency_ms = int((time.perf_counter() - primary_started) * 1000)
    input_tokens, output_tokens, cost, within_budget = await _record_usage(db, team, usage_records)
    response["model"] = requested_model
    response["usage"] = {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    elapsed = int((time.perf_counter() - started) * 1000)
    _queue_trace(
        background_tasks,
        team_id=team.id,
        route=team.routing_policy,
        provider=provider_name,
        model=requested_model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_inr=cost,
        latency_ms=elapsed,
        cache_hit=False,
        fallback=fallback,
        status="success" if within_budget else "budget_exceeded",
    )
    if not within_budget:
        return _api_error(
            ValueError(
                "Monthly team token or INR budget was exceeded; provider usage was accounted."
            ),
            429,
            background_tasks,
        )
    if cache_allowed:
        try:
            await store_cached_response(
                db,
                team.id,
                cache_model,
                redacted_messages[0]["content"],
                response,
                query_embedding,
            )
        except SQLAlchemyError:
            logger.exception("Semantic cache write failed.")
    if candidate_provider and candidate_provider != provider_name:
        primary_model = request.app.state.provider_router.providers[provider_name].model
        background_tasks.add_task(
            _enqueue_shadow_safely,
            make_shadow_job(
                team_id=team.id,
                primary_provider=provider_name,
                candidate_provider=candidate_provider,
                primary_model=primary_model,
                primary_latency_ms=primary_latency_ms,
                primary_response=response,
                request=payload,
            ),
        )
    if body.stream:
        return StreamingResponse(
            _stream_from_completion(response),
            media_type="text/event-stream",
            background=background_tasks,
        )
    return JSONResponse(response, background=background_tasks)


@router.get("/api/cache/metrics")
async def read_cache_metrics(auth: TeamDep) -> dict[str, float]:
    return {"hit_rate": await cache_hit_rate(auth.team.id)}
