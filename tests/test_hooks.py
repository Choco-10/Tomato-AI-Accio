from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import test_hooks
from app.db_models import ApiKey, Team


class FakeSession:
    def __init__(self) -> None:
        self.records = []
        self.committed = False

    def add(self, record) -> None:
        self.records.append(record)

    async def flush(self) -> None:
        next(record for record in self.records if isinstance(record, Team)).id = "team-id"

    async def commit(self) -> None:
        self.committed = True


@pytest.mark.asyncio
async def test_eval_provider_hook_keeps_exact_response_shape(monkeypatch) -> None:
    monkeypatch.setattr(
        test_hooks,
        "get_settings",
        lambda: SimpleNamespace(eval_hooks_enabled=True),
    )
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(provider_router=SimpleNamespace(providers={"groq": object()}))
        )
    )

    assert await test_hooks.list_eval_providers(request) == {"providers": ["groq"]}


@pytest.mark.asyncio
async def test_eval_team_hook_returns_one_key_and_stores_only_its_hash(monkeypatch) -> None:
    raw_key = "tomato_test_key"
    session = FakeSession()
    monkeypatch.setattr(
        test_hooks,
        "get_settings",
        lambda: SimpleNamespace(eval_hooks_enabled=True),
    )
    monkeypatch.setattr(test_hooks, "create_api_key", lambda: raw_key)

    result = await test_hooks.create_eval_team(
        test_hooks.EvalTeamRequest(rpm=30, budget_inr=12, blocked_topics=["private"]),
        session,
    )

    key_record = next(record for record in session.records if isinstance(record, ApiKey))
    assert result == {"api_key": raw_key}
    assert key_record.key_hash == test_hooks.hash_api_key(raw_key)
    assert key_record.key_hash != raw_key
    assert key_record.team_id == "team-id"
    assert session.committed


@pytest.mark.asyncio
async def test_disabled_eval_hooks_return_404(monkeypatch) -> None:
    monkeypatch.setattr(
        test_hooks,
        "get_settings",
        lambda: SimpleNamespace(eval_hooks_enabled=False),
    )

    with pytest.raises(HTTPException) as exc:
        test_hooks._require_eval_hooks()

    assert exc.value.status_code == 404
