import asyncio
from decimal import Decimal

from sqlalchemy import select

from app.auth import create_api_key, hash_api_key
from app.database import SessionFactory, initialize_database
from app.db_models import ApiKey, Team


async def seed_demo_team() -> None:
    await initialize_database()
    async with SessionFactory() as session:
        existing = await session.scalar(select(Team).where(Team.name == "hackathon-demo"))
        if existing:
            raise RuntimeError(
                "hackathon-demo already exists. Create a separate key from the admin UI."
            )
        raw_key = create_api_key()
        team = Team(
            name="hackathon-demo",
            rpm=60,
            budget_inr=Decimal("0"),
            token_budget=0,
            blocked_topics=[],
            routing_policy="cheapest",
        )
        session.add(team)
        await session.flush()
        session.add(
            ApiKey(
                team_id=team.id,
                key_hash=hash_api_key(raw_key),
                prefix=raw_key[:12],
                rpm=team.rpm,
            )
        )
        await session.commit()
    print(f"One-time API key (save securely): {raw_key}")


if __name__ == "__main__":
    asyncio.run(seed_demo_team())
