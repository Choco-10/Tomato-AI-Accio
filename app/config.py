from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str = "change-me"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    openrouter_api_key: str = ""
    openrouter_model: str = "openrouter/free"
    provider_timeout_seconds: float = 30
    gemini_api_key: str = ""
    gemini_embedding_model: str = "gemini-embedding-2"
    eval_hooks_enabled: bool = False
    cache_similarity_threshold: float = 0.92
    cache_ttl_seconds: int = 3600
    groq_input_inr_per_million: float = 0
    groq_output_inr_per_million: float = 0
    openrouter_input_inr_per_million: float = 0
    openrouter_output_inr_per_million: float = 0
    queue_backend: str = "redis"
    worker_url: str = ""
    worker_token: str = ""
    qstash_token: str = ""
    qstash_url: str = "https://qstash.upstash.io"


@lru_cache
def get_settings() -> Settings:
    return Settings()
