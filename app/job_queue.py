import json
import logging
from typing import Any

import httpx
from redis.exceptions import RedisError

from app.config import Settings, get_settings
from app.redis_client import get_redis

logger = logging.getLogger(__name__)
STREAM_NAME = "tomato:jobs"


class QueueError(RuntimeError):
    pass


def queue_configuration_error(settings: Settings) -> str | None:
    backend = settings.queue_backend.strip().casefold()
    if backend not in {"redis", "qstash"}:
        return "QUEUE_BACKEND must be either redis or qstash."
    if settings.app_env.strip().casefold() == "vercel" and backend != "qstash":
        return "Vercel deployments require QUEUE_BACKEND=qstash."
    if backend == "qstash":
        missing = [
            name
            for name, value in (
                ("QSTASH_TOKEN", settings.qstash_token),
                ("WORKER_URL", settings.worker_url),
                ("WORKER_TOKEN", settings.worker_token),
            )
            if not value
        ]
        if missing:
            return f"QStash requires {', '.join(missing)}."
    return None


async def enqueue_job(job_type: str, payload: dict[str, Any]) -> None:
    settings = get_settings()
    configuration_error = queue_configuration_error(settings)
    if configuration_error:
        raise QueueError(configuration_error)

    message = {"type": job_type, "payload": payload}
    if settings.queue_backend.strip().casefold() == "qstash":
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.post(
                    f"{settings.qstash_url.rstrip('/')}/v2/publish/{settings.worker_url.rstrip('/')}/internal/jobs",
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
