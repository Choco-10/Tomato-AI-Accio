from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.db_models import EvalDataset, EvalRun, Team
from app.errors import ProviderError
from app.jobs import run_evaluation


class FakeSession:
    def __init__(self, run, dataset, team, prompts):
        self.records = {EvalRun: run, EvalDataset: dataset, Team: team}
        self.prompts = prompts

    async def get(self, model, _record_id):
        return self.records[model]

    async def scalars(self, _statement):
        return SimpleNamespace(all=lambda: self.prompts)

    async def commit(self):
        return None


class FailedProvider:
    model = "groq-test-model"

    async def complete(self, _request):
        raise ProviderError("provider timed out", 504, True)


class SuccessfulProvider:
    def __init__(self, model, content) -> None:
        self.model = model
        self.content = content
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.content}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2},
        }


@pytest.mark.asyncio
async def test_eval_latency_includes_failed_provider_attempts(monkeypatch) -> None:
    run = SimpleNamespace(id="run-id", status="queued", results={})
    dataset = SimpleNamespace(
        examples=[{"input": "question", "variables": {}}],
    )
    team = SimpleNamespace(id="team-id")
    prompts = [
        SimpleNamespace(version=1, body="prompt one"),
        SimpleNamespace(version=2, body="prompt two"),
    ]
    session = FakeSession(run, dataset, team, prompts)
    times = iter([0.0, 5.0, 10.0, 17.0])

    async def no_op(*_args):
        return None

    monkeypatch.setattr("app.jobs.configured_providers", lambda: {"groq": FailedProvider()})
    monkeypatch.setattr("app.jobs.get_team_for_request", no_op)
    monkeypatch.setattr("app.jobs.time.perf_counter", lambda: next(times))

    await run_evaluation(
        session,
        {
            "run_id": run.id,
            "dataset_id": "dataset-id",
            "team_id": team.id,
            "prompt_name": "refund",
            "models": ["groq"],
        },
    )

    assert run.status == "completed"
    assert [item["latency_ms_avg"] for item in run.results["comparisons"]] == [5000, 7000]
    assert [item["errors"] for item in run.results["comparisons"]] == [1, 1]


@pytest.mark.asyncio
async def test_eval_compares_two_prompt_versions_across_two_providers(monkeypatch) -> None:
    run = SimpleNamespace(id="run-id", status="queued", results={})
    dataset = SimpleNamespace(
        examples=[
            {
                "input": "Can I return this?",
                "variables": {"policy": "within 30 days"},
                "expected_contains": "refund",
            }
        ],
    )
    team = SimpleNamespace(id="team-id")
    prompts = [
        SimpleNamespace(version=1, body="Policy: {{policy}}"),
        SimpleNamespace(version=2, body="Return rules: {{policy}}"),
    ]
    session = FakeSession(run, dataset, team, prompts)
    groq = SuccessfulProvider("groq-model", "Refund is available.")
    openrouter = SuccessfulProvider("router-model", "Refund is available.")
    traces = []

    async def allow_team(*_args):
        return None

    async def within_budget(*_args):
        return True

    async def save_trace(_session, data):
        traces.append(data)

    monkeypatch.setattr(
        "app.jobs.configured_providers",
        lambda: {"groq": groq, "openrouter": openrouter},
    )
    monkeypatch.setattr("app.jobs.get_team_for_request", allow_team)
    monkeypatch.setattr("app.jobs.record_usage", within_budget)
    monkeypatch.setattr("app.jobs.store_trace", save_trace)
    monkeypatch.setattr("app.jobs.calculate_cost_inr", lambda *_args: Decimal("0"))

    await run_evaluation(
        session,
        {
            "run_id": run.id,
            "dataset_id": "dataset-id",
            "team_id": team.id,
            "prompt_name": "refund",
            "models": ["groq", "openrouter"],
        },
    )

    comparisons = run.results["comparisons"]
    assert run.status == "completed"
    assert len(comparisons) == 4
    assert all(item["accuracy"] == 1 for item in comparisons)
    assert all(item["errors"] == 0 for item in comparisons)
    assert len(groq.requests) == len(openrouter.requests) == 2
    assert groq.requests[0]["messages"][0]["content"] == "Policy: within 30 days"
    assert len(traces) == 4


@pytest.mark.asyncio
async def test_shadow_jobs_are_dispatched_to_the_comparison_runner(monkeypatch) -> None:
    from app.jobs import process_job

    expected = {"candidate_provider": "openrouter"}
    received = []

    async def run_shadow(_session, payload):
        received.append(payload)

    monkeypatch.setattr("app.jobs.run_shadow_comparison", run_shadow)

    await process_job(object(), {"type": "shadow", "payload": expected})

    assert received == [expected]
