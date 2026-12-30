from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://auction:auction@localhost:5432/auction"
    redis_url: str = "redis://localhost:6379/0"
    item_cache_ttl_seconds: int = Field(default=60, ge=10)
    # No default: a guessable signing key would let anyone mint an admin token.
    jwt_secret: str = Field(min_length=32)
    jwt_ttl_minutes: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
