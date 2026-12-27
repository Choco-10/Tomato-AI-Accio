import asyncio
import json
import logging

from redis.exceptions import RedisError, ResponseError
from sqlalchemy.exc import SQLAlchemyError

from app.database import SessionFactory, initialize_database
from app.jobs import process_job
from app.redis_client import get_redis

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
STREAM = "tomato:jobs"
GROUP = "tomato-workers"
CONSUMER = "worker-1"


async def run_worker() -> None:
    await initialize_database()
    redis = get_redis()
    try:
        await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    while True:
        try:
            reclaimed = await redis.xautoclaim(
                STREAM, GROUP, CONSUMER, min_idle_time=60000, start_id="0", count=10
            )
            claimed_records = reclaimed[1]
            batches = await redis.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=10, block=5000)
        except RedisError:
            logger.exception("Redis Streams read failed; retrying.")
            await asyncio.sleep(2)
            continue
        records_to_process = [(STREAM, claimed_records)] if claimed_records else []
        records_to_process.extend(batches)
        for _, records in records_to_process:
            for message_id, fields in records:
                try:
                    message = json.loads(fields["message"])
                    async with SessionFactory() as session:
                        await process_job(session, message)
                except (KeyError, ValueError):
                    logger.exception("Discarding malformed async job %s.", message_id)
                except SQLAlchemyError:
                    logger.exception("Async job %s failed while persisting.", message_id)
                    continue
                try:
                    await redis.xack(STREAM, GROUP, message_id)
                except RedisError:
                    logger.exception("Could not acknowledge async job %s.", message_id)


if __name__ == "__main__":
    asyncio.run(run_worker())
