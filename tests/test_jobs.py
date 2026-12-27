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
