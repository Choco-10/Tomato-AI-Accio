import asyncio
import math
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from app import gateway
from app.auth import TeamAuth, require_team
from app.config import Settings
from app.database import get_session
from app.job_queue import QueueError
from app.main import create_app

PROVIDER_DELAY_SECONDS = 0.01
CONCURRENT_STREAMS = 50


class FakeSession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def scalar(self, _query):
        return None

    def in_transaction(self) -> bool:
        return False


class FakeUpstream:
    async def aiter_lines(self):
        await asyncio.sleep(PROVIDER_DELAY_SECONDS)
        yield 'data: {"choices":[{"delta":{"role":"assistant","content":"ok"}}]}'
        yield ""
        yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
        yield ""
        yield 'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        yield ""
        yield "data: [DONE]"
        yield ""


class FakeStreamManager:
    async def __aexit__(self, *_args) -> None:
        return None


class FakeRouter:
    def __init__(self) -> None:
        self.providers = {
            "groq": SimpleNamespace(model="fake-primary-model"),
            "openrouter": SimpleNamespace(model="fake-candidate-model"),
        }

    async def complete(self, *_args):
        return (
            {
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            },
            "groq",
            False,
            2,
        )

    async def open_stream(self, *_args):
        return FakeStreamManager(), FakeUpstream(), "groq", False


class ResponseTimingASGI:
    def __init__(self, app, measurements) -> None:
        self.app = app
        self.measurements = measurements

    async def __call__(self, scope, receive, send) -> None:
        started = time.perf_counter()

        async def measured_send(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.measurements.append((time.perf_counter() - started) * 1000)

        await self.app(scope, receive, measured_send)


def percentile(values: list[float], value: float) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(value * len(ordered)) - 1]


async def configure_test_app(monkeypatch) -> FastAPI:
    app = create_app()
    server_latencies = []
    settings = Settings()
    team = SimpleNamespace(id="load-team", routing_policy="cheapest", blocked_topics=[])
    auth = TeamAuth(
        team=team,
        api_key=SimpleNamespace(id="load-key", rpm=CONCURRENT_STREAMS + 1),
    )

    async def provide_auth():
        return auth

    async def provide_session():
        yield FakeSession()

    async def get_team(_session, _team_id):
        return team

    async def allow_request(*_args, **_kwargs):
        return None

    async def account_usage(*_args, **_kwargs):
        return 0, 0, 0, True

    async def no_trace(*_args, **_kwargs):
        return None

    monkeypatch.setattr(gateway, "enforce_rate_limit", allow_request)
    monkeypatch.setattr(gateway, "get_team_for_request", get_team)
    monkeypatch.setattr(gateway, "record_usage", account_usage)
    monkeypatch.setattr(gateway, "enqueue_trace", no_trace)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    app.dependency_overrides[require_team] = provide_auth
    app.dependency_overrides[get_session] = provide_session
    app.state.provider_router = FakeRouter()
    app.state.server_latencies = server_latencies
    return app


@pytest.mark.asyncio
async def test_fifty_concurrent_streams_report_mock_provider_excluded_overhead(
    monkeypatch,
) -> None:
    app = await configure_test_app(monkeypatch)
    timed_app = ResponseTimingASGI(app, app.state.server_latencies)
    server = uvicorn.Server(
        uvicorn.Config(
            timed_app,
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="off",
            access_log=False,
            ws="none",
        )
    )
    server_task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.01)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": "synthetic load-test request"}],
        "temperature": 0.5,
        "stream": True,
    }

    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            limits=httpx.Limits(max_connections=CONCURRENT_STREAMS),
        ) as client:

            async def send_stream() -> float:
                started = time.perf_counter()
                response = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer synthetic-load-key"},
                    json=body,
                )
                elapsed_ms = (time.perf_counter() - started) * 1000
                assert response.status_code == 200
                assert "data: [DONE]" in response.text
                assert response.text.count("\n\n") == 4
                return elapsed_ms

            latencies = await asyncio.gather(*(send_stream() for _ in range(CONCURRENT_STREAMS)))
    finally:
        server.should_exit = True
        await server_task

    server_p95_ms = percentile(app.state.server_latencies, 0.95)
    overhead_p95_ms = max(
        0.0,
        server_p95_ms - PROVIDER_DELAY_SECONDS * 1000,
    )
    print(
        f"streams={CONCURRENT_STREAMS} "
        f"p95_client_ms={percentile(latencies, 0.95):.2f} "
        f"p95_server_ms={server_p95_ms:.2f} "
        f"provider_delay_ms={PROVIDER_DELAY_SECONDS * 1000:.0f} "
        f"adjusted_overhead_p95_ms={overhead_p95_ms:.2f} "
        f"target={'PASS' if overhead_p95_ms < 50 else 'FAIL'}"
    )
    assert len(latencies) == CONCURRENT_STREAMS
    assert all(value >= 0 for value in latencies)


@pytest.mark.asyncio
async def test_shadow_header_queues_sanitized_comparison_after_primary_response(
    monkeypatch,
) -> None:
    app = await configure_test_app(monkeypatch)
    queued = []

    async def enqueue_shadow(payload):
        queued.append(payload)

    monkeypatch.setattr(gateway, "enqueue_shadow_comparison", enqueue_shadow)
    transport = httpx.ASGITransport(app=app)
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": "Contact me at user@example.com"}],
        "temperature": 0.5,
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": "Bearer synthetic-load-key",
                "X-Tomato-Shadow-Provider": "openrouter",
            },
            json=body,
        )

    assert response.status_code == 200
    assert len(queued) == 1
    assert queued[0]["primary_provider"] == "groq"
    assert queued[0]["candidate_provider"] == "openrouter"
    assert "user@example.com" not in str(queued[0])
    assert "[EMAIL_REDACTED]" in str(queued[0])
    assert len(queued[0]["primary_output_hash"]) == 64
    assert queued[0]["primary_output_hash"] != "ok"


@pytest.mark.asyncio
async def test_shadow_header_rejects_unknown_candidate_without_calling_provider(
    monkeypatch,
) -> None:
    app = await configure_test_app(monkeypatch)
    transport = httpx.ASGITransport(app=app)
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": "synthetic request"}],
        "temperature": 0.5,
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": "Bearer synthetic-load-key",
                "X-Tomato-Shadow-Provider": "unknown",
            },
            json=body,
        )

    assert response.status_code == 400
    assert "Unknown provider" in response.json()["error"]["message"]


@pytest.mark.asyncio
async def test_shadow_queue_failure_does_not_fail_primary_response(monkeypatch, caplog) -> None:
    app = await configure_test_app(monkeypatch)

    async def fail_enqueue(_payload):
        raise QueueError("synthetic QStash failure")

    monkeypatch.setattr(gateway, "enqueue_shadow_comparison", fail_enqueue)
    transport = httpx.ASGITransport(app=app)
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": "synthetic request"}],
        "temperature": 0.5,
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": "Bearer synthetic-load-key",
                "X-Tomato-Shadow-Provider": "openrouter",
            },
            json=body,
        )

    assert response.status_code == 200
    assert "Could not enqueue shadow comparison." in caplog.text


@pytest.mark.asyncio
async def test_refund_agent_survives_trace_queue_failure(monkeypatch, caplog) -> None:
    app = await configure_test_app(monkeypatch)

    async def fail_enqueue(**_fields):
        raise QueueError("synthetic QStash failure")

    monkeypatch.setattr(gateway, "enqueue_trace", fail_enqueue)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/agent/refund",
            headers={
                "Authorization": "Bearer synthetic-load-key",
                "Content-Type": "application/json",
            },
            json={"customer_message": "Please check order TOM-1001."},
        )

    assert response.status_code == 200
    assert response.json()["resolution"] == "ok"
    assert "Could not enqueue request trace." in caplog.text


@pytest.mark.asyncio
async def test_streaming_shadow_queues_comparison_after_sse_completion(monkeypatch) -> None:
    app = await configure_test_app(monkeypatch)
    queued = []

    async def enqueue_shadow(payload):
        queued.append(payload)

    monkeypatch.setattr(gateway, "enqueue_shadow_comparison", enqueue_shadow)
    transport = httpx.ASGITransport(app=app)
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": "synthetic streaming request"}],
        "temperature": 0.5,
        "stream": True,
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": "Bearer synthetic-load-key",
                "X-Tomato-Shadow-Provider": "openrouter",
            },
            json=body,
        )

    assert response.status_code == 200
    assert "data: [DONE]" in response.text
    assert len(queued) == 1
    assert queued[0]["request"]["stream"] is False
    assert queued[0]["primary_provider"] == "groq"
