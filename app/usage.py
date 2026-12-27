from datetime import UTC, datetime
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db_models import Team


def current_period() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


async def get_team_for_request(session: AsyncSession, team_id: str) -> Team:
    team = await session.scalar(select(Team).where(Team.id == team_id))
    if team is None or not team.active:
        raise HTTPException(status_code=401, detail="Team is unavailable.")
    period = current_period()
    if team.budget_period != period:
        await session.execute(
            update(Team)
            .where(Team.id == team_id, Team.budget_period != period)
            .values(budget_period=period, spent_inr=Decimal("0"), tokens_used=0)
        )
        await session.commit()
        await session.refresh(team)
    if team.budget_inr > 0 and team.spent_inr >= team.budget_inr:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "budget_exceeded",
                "message": "Team has reached its monthly INR budget.",
            },
        )
    if team.token_budget > 0 and team.tokens_used >= team.token_budget:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "token_budget_exceeded",
                "message": "Team has reached its monthly token budget.",
            },
        )
    return team


def calculate_cost_inr(provider_name: str, input_tokens: int, output_tokens: int) -> Decimal:
    settings = get_settings()
    if provider_name == "groq":
        input_rate = settings.groq_input_inr_per_million
        output_rate = settings.groq_output_inr_per_million
    elif provider_name == "openrouter":
        input_rate = settings.openrouter_input_inr_per_million
        output_rate = settings.openrouter_output_inr_per_million
    else:
        return Decimal("0")
    cost = (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000
    return Decimal(str(cost)).quantize(Decimal("0.000001"))


async def record_usage(
    session: AsyncSession,
    team: Team,
    input_tokens: int,
    output_tokens: int,
    cost_inr: Decimal,
) -> bool:
    period = current_period()
    result = await session.execute(
        update(Team)
        .where(Team.id == team.id)
        .values(
            spent_inr=case(
                (Team.budget_period == period, Team.spent_inr + cost_inr),
                else_=cost_inr,
            ),
            tokens_used=case(
                (Team.budget_period == period, Team.tokens_used + input_tokens + output_tokens),
                else_=input_tokens + output_tokens,
            ),
            budget_period=period,
        )
        .returning(Team.spent_inr, Team.tokens_used, Team.budget_inr, Team.token_budget)
    )
    spent_inr, tokens_used, budget_inr, token_budget = result.one()
    await session.commit()
    return not (
        (budget_inr > 0 and spent_inr > budget_inr)
        or (token_budget > 0 and tokens_used > token_budget)
    )
