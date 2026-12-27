import hashlib
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session
from app.db_models import ApiKey, Team

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@dataclass(frozen=True)
class TeamAuth:
    team: Team
    api_key: ApiKey


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def create_api_key() -> str:
    return f"tomato_{secrets.token_urlsafe(32)}"


async def require_team(
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> TeamAuth:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Bearer API key required."
        )
    raw_key = authorization.removeprefix("Bearer ").strip()
    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Bearer API key required."
        )

    result = await session.execute(
        select(ApiKey, Team)
        .join(Team, ApiKey.team_id == Team.id)
        .where(
            ApiKey.key_hash == hash_api_key(raw_key),
            ApiKey.active.is_(True),
            Team.active.is_(True),
        )
    )
    row = result.first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")
    return TeamAuth(team=row[1], api_key=row[0])


async def require_admin(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = get_settings().admin_token
    if expected == "change-me":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Set ADMIN_TOKEN before using control-plane endpoints.",
        )
    if not authorization or not secrets.compare_digest(authorization, f"Bearer {expected}"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin token required."
        )
