import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db_models import SemanticCacheEntry
from app.errors import ProviderError
from app.redis_client import get_redis

logger = logging.getLogger(__name__)


def cacheable_request(payload: dict[str, Any], pii_was_redacted: bool) -> bool:
    if (
        pii_was_redacted
        or payload.get("stream")
        or payload.get("tools")
        or payload.get("tool_choice")
    ):
        return False
    if payload.get("response_format"):
        return False
    messages = payload.get("messages", [])
    return (
        len(messages) == 1
        and messages[0].get("role") == "user"
        and isinstance(messages[0].get("content"), str)
        and float(payload.get("temperature", 0)) <= 0.2
    )


def _cache_text(team_id: str, model: str, message: str) -> str:
    return f"team={team_id}\nmodel={model}\n{message.strip()}"


async def create_embedding(text: str) -> list[float] | None:
    settings = get_settings()
    if not settings.gemini_api_key:
        return None
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_embedding_model}:embedContent"
    )
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                url,
                params={"key": settings.gemini_api_key},
                json={
                    "model": f"models/{settings.gemini_embedding_model}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": 768,
                },
            )
        response.raise_for_status()
        values = response.json()["embedding"]["values"]
        if len(values) != 768:
            raise ProviderError("Embedding provider returned an unexpected vector dimension.")
        return values
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        logger.warning("Semantic cache embedding request failed: %s", type(exc).__name__)
        return None


async def find_cached_response(
    session: AsyncSession,
    team_id: str,
    model: str,
    message: str,
) -> tuple[dict[str, Any] | None, list[float] | None]:
    embedding = await create_embedding(_cache_text(team_id, model, message))
    if embedding is None:
        return None, None
    result = await session.execute(
        select(
            SemanticCacheEntry,
            SemanticCacheEntry.embedding.cosine_distance(embedding).label("distance"),
        )
        .where(
            SemanticCacheEntry.team_id == team_id,
            SemanticCacheEntry.expires_at > datetime.now(UTC),
        )
        .order_by("distance")
        .limit(1)
    )
    row = result.first()
    if row is None:
        return None, embedding
    nearest, distance = row
    similarity = 1 - float(distance)
    if similarity < get_settings().cache_similarity_threshold:
        return None, embedding
    return nearest.response_json, embedding


async def store_cached_response(
    session: AsyncSession,
    team_id: str,
    model: str,
    message: str,
    response: dict[str, Any],
    embedding: list[float] | None = None,
) -> None:
    if embedding is None:
        embedding = await create_embedding(_cache_text(team_id, model, message))
    if embedding is None:
        return
    text_key = _cache_text(team_id, model, message)
    key_hash = hashlib.sha256(text_key.encode("utf-8")).hexdigest()
    expiry = datetime.now(UTC) + timedelta(seconds=get_settings().cache_ttl_seconds)
    statement = (
        insert(SemanticCacheEntry)
        .values(
            id=str(uuid4()),
            team_id=team_id,
            cache_key=key_hash,
            embedding=embedding,
            response_json=response,
            expires_at=expiry,
        )
        .on_conflict_do_update(
            index_elements=[SemanticCacheEntry.team_id, SemanticCacheEntry.cache_key],
            set_={
                "embedding": embedding,
                "response_json": response,
                "expires_at": expiry,
                "created_at": datetime.now(UTC),
            },
        )
    )
    await session.execute(statement)
    await session.commit()


async def record_cache_metric(team_id: str, hit: bool) -> None:
    redis = get_redis()
    try:
        await redis.hincrby(f"tomato:cache:metrics:{team_id}", "hits" if hit else "misses", 1)
    except RedisError as exc:
        logger.warning("Cache metric update failed: %s", type(exc).__name__)


async def cache_hit_rate(team_id: str) -> float:
    redis = get_redis()
    try:
        counts = await redis.hgetall(f"tomato:cache:metrics:{team_id}")
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Cache metrics are unavailable.") from exc
    hits = int(counts.get("hits", 0))
    total = hits + int(counts.get("misses", 0))
    return hits / total if total else 0.0
