"""Application configuration via pydantic-settings.

All secrets come from environment variables (dev: .env, prod: Vault/Lockbox).
PII processing occurs only on RU-jurisdiction servers (152-ФЗ compliance).
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App ---
    app_env: Literal["development", "staging", "production"] = "development"
    app_secret_key: str = Field(min_length=32)
    app_debug: bool = False
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    # --- Database ---
    database_url: PostgresDsn
    postgres_pool_size: int = 20
    postgres_max_overflow: int = 10

    # --- Redis ---
    redis_url: RedisDsn
    redis_semantic_cache_db: int = 1
    redis_rate_limit_db: int = 2

    # --- Celery ---
    celery_broker_url: str
    celery_result_backend: str

    # --- AI Providers ---
    yandex_gpt_api_key: str
    yandex_gpt_folder_id: str
    yandex_gpt_lite_model: str = "yandexgpt-lite"
    yandex_gpt_pro_model: str = "yandexgpt"
    kandinsky_api_key: str
    kandinsky_secret_key: str
    gemini_api_key: str

    semantic_cache_similarity_threshold: float = Field(default=0.92, ge=0.0, le=1.0)
    semantic_cache_ttl_seconds: int = 86400

    circuit_breaker_fail_threshold: int = 5
    circuit_breaker_reset_timeout: int = 60

    # --- Payments ---
    yookassa_shop_id: str
    yookassa_secret_key: str
    yookassa_webhook_secret: str
    cloudpayments_public_id: str
    cloudpayments_api_secret: str

    # --- Observability ---
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = Field(default=0.1, ge=0.0, le=1.0)
    langfuse_secret_key: str = ""
    langfuse_public_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # --- Social posting ---
    telegram_bot_token: str = ""
    vk_access_token: str = ""
    vk_api_version: str = "5.199"

    # --- Subscription limits ---
    free_trial_days: int = 14
    free_plan_generations: int = 30
    start_plan_generations: int = 100
    podyom_soft_cap_generations: int = 10000

    # --- Security ---
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_refresh_token_expire_days: int = 30

    @field_validator("database_url", mode="before")
    @classmethod
    def assemble_db_url(cls, v: str) -> str:
        """Ensure asyncpg driver is used."""
        if isinstance(v, str) and v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+asyncpg://", 1)
        return v

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def database_url_str(self) -> str:
        return str(self.database_url)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton. Call once per process."""
    return Settings()  # type: ignore[call-arg]
