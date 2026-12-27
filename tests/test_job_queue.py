from app.config import Settings
from app.job_queue import queue_configuration_error


def test_vercel_rejects_redis_streams_without_a_persistent_worker() -> None:
    error = queue_configuration_error(Settings(app_env="vercel", queue_backend="redis"))

    assert error == "Vercel deployments require QUEUE_BACKEND=qstash."


def test_qstash_requires_publish_and_worker_credentials() -> None:
    error = queue_configuration_error(
        Settings(
            queue_backend="qstash",
            qstash_token="",
            worker_url="",
            worker_token="",
        )
    )

    assert error == "QStash requires QSTASH_TOKEN, WORKER_URL, WORKER_TOKEN."


def test_configured_qstash_and_local_redis_are_accepted() -> None:
    qstash_error = queue_configuration_error(
        Settings(
            app_env="vercel",
            queue_backend="qstash",
            qstash_token="publish-token",
            worker_url="https://example.vercel.app",
            worker_token="worker-token",
        )
    )
    redis_error = queue_configuration_error(Settings(app_env="development"))

    assert qstash_error is None
    assert redis_error is None
