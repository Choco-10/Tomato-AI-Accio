import time

from fastapi import HTTPException
from redis.exceptions import RedisError

from app.redis_client import get_redis


async def enforce_rate_limit(key_id: str, rpm: int) -> None:
    redis = get_redis()
    minute = int(time.time() // 60)
    key = f"tomato:rate:{key_id}:{minute}"
    try:
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 120)
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Rate-limit service is unavailable.") from exc
    if count > rpm:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "rate_limit_exceeded",
                "message": f"Key limit is {rpm} requests per minute.",
            },
            headers={"Retry-After": str(60 - int(time.time() % 60))},
        )
