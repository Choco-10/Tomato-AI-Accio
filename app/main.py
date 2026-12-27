import hmac
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.agent import router as agent_router
from app.config import get_settings
from app.control_plane import router as control_plane_router
from app.database import SessionFactory, engine, initialize_database
from app.db_models import MockOrder
from app.gateway import router as gateway_router
from app.job_queue import queue_configuration_error
from app.jobs import process_job
from app.providers import configured_providers
from app.redis_client import get_redis
from app.routing import ProviderRouter
from app.test_hooks import router as test_hooks_router


async def seed_mock_orders() -> None:
    async with SessionFactory() as session:
        await session.execute(
            insert(MockOrder)
            .values(
                [
                    {
                        "order_id": "TOM-1001",
                        "customer_name": "Asha Demo",
                        "item": "Wireless headphones",
                        "amount_inr": Decimal("2499.00"),
                        "status": "delivered",
                        "refund_status": "not_requested",
                    },
                    {
                        "order_id": "TOM-1002",
                        "customer_name": "Ravi Example",
                        "item": "Coffee maker",
                        "amount_inr": Decimal("4599.00"),
                        "status": "delivered",
                        "refund_status": "not_requested",
                    },
                    {
                        "order_id": "TOM-1003",
                        "customer_name": "Nina Sample",
                        "item": "Desk lamp",
                        "amount_inr": Decimal("1299.00"),
                        "status": "shipped",
                        "refund_status": "not_requested",
                    },
                ]
            )
            .on_conflict_do_nothing(index_elements=[MockOrder.order_id])
        )
        await session.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await initialize_database()
    await seed_mock_orders()
    yield
    await engine.dispose()
    await get_redis().aclose()


def create_app(
    *,
    include_gateway: bool = True,
    include_control_plane: bool = True,
    include_agent: bool = True,
    include_test_hooks: bool = True,
    include_job_api: bool = True,
) -> FastAPI:
    application = FastAPI(
        title="Tomato AI Platform",
        version="0.1.0",
        description="Multi-tenant OpenAI-compatible LLM gateway.",
        lifespan=lifespan,
    )
    application.state.provider_router = ProviderRouter(configured_providers())
    if include_gateway:
        application.include_router(gateway_router)
    if include_control_plane:
        application.include_router(control_plane_router)
    if include_agent:
        application.include_router(agent_router)
    if include_test_hooks:
        application.include_router(test_hooks_router)

    @application.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin", status_code=307)

    @application.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz")
    async def ready() -> dict[str, str]:
        configuration_error = queue_configuration_error(get_settings())
        if configuration_error:
            raise HTTPException(status_code=503, detail=configuration_error)
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            await get_redis().ping()
        except (SQLAlchemyError, OSError, RedisError) as exc:
            raise HTTPException(
                status_code=503, detail="Database or Redis is unavailable."
            ) from exc
        return {"status": "ready"}

    if include_job_api:

        @application.post("/internal/jobs")
        async def receive_job(
            message: dict[str, Any],
            worker_token: Annotated[str | None, Header(alias="X-Tomato-Worker-Token")] = None,
        ) -> JSONResponse:
            settings = get_settings()
            if (
                not settings.worker_token
                or not worker_token
                or not hmac.compare_digest(settings.worker_token, worker_token)
            ):
                raise HTTPException(status_code=401, detail="Invalid worker token.")
            async with SessionFactory() as session:
                await process_job(session, message)
            return JSONResponse({"status": "processed"}, status_code=202)

    return application


app = create_app()
