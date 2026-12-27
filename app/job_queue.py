import json
import logging
from typing import Any

import httpx
from redis.exceptions import RedisError

from app.config import get_settings
from app.redis_client import get_redis

logger = logging.getLogger(__name__)
STREAM_NAME = "tomato:jobs"


class QueueError(RuntimeError):
    pass


async def enqueue_job(job_type: str, payload: dict[str, Any]) -> None:
    settings = get_settings()
    message = {"type": job_type, "payload": payload}
    if settings.queue_backend == "qstash":
        if not settings.qstash_token or not settings.worker_url or not settings.worker_token:
            raise QueueError("QStash requires QSTASH_TOKEN, WORKER_URL, and WORKER_TOKEN.")
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.post(
                    f"https://qstash.upstash.io/v2/publish/{settings.worker_url}/internal/jobs",
                    headers={
                        "Authorization": f"Bearer {settings.qstash_token}",
                        "Upstash-Forward-X-Tomato-Worker-Token": settings.worker_token,
                    },
                    json=message,
                )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.exception("Failed to enqueue %s job in QStash.", job_type)
            raise QueueError(f"Could not enqueue {job_type} job.") from exc
        return

    try:
        await get_redis().xadd(
            STREAM_NAME,
            {"message": json.dumps(message, separators=(",", ":"))},
            maxlen=10000,
            approximate=True,
        )
    except RedisError as exc:
        logger.exception("Failed to enqueue %s job in Redis Streams.", job_type)
        raise QueueError(f"Could not enqueue {job_type} job.") from exc
