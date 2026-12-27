from decimal import Decimal
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_api_key, hash_api_key
from app.config import get_settings
from app.database import get_session
from app.db_models import ApiKey, Team
from app.schemas import EvalTeamRequest

router = APIRouter()
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _require_eval_hooks() -> None:
    if not get_settings().eval_hooks_enabled:
        raise HTTPException(status_code=404, detail="Evaluation hooks are disabled.")


@router.post("/api/eval/team")
async def create_eval_team(body: EvalTeamRequest, session: SessionDep) -> dict[str, str]:
    _require_eval_hooks()
    raw_key = create_api_key()
    team = Team(
        name=f"eval-{uuid4().hex[:12]}",
        rpm=body.rpm,
        budget_inr=Decimal(str(body.budget_inr)),
        blocked_topics=body.blocked_topics,
        routing_policy="cheapest",
    )
    session.add(team)
    await session.flush()
    session.add(
        ApiKey(
            team_id=team.id,
            key_hash=hash_api_key(raw_key),
            prefix=raw_key[:12],
            rpm=body.rpm,
        )
    )
    await session.commit()
    return {"api_key": raw_key}


@router.get("/api/eval/providers")
async def list_eval_providers(request: Request) -> dict[str, list[str]]:
    _require_eval_hooks()
    return {"providers": list(request.app.state.provider_router.providers)}
