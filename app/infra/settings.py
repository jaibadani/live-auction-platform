from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://auction:auction@localhost:5432/auction"
    # A copy of the database for lists that may be a moment old. Empty: use the main one.
    replica_url: str = ""
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)
    redis_url: str = "redis://localhost:6379/0"
    kafka_bootstrap: str = "localhost:9092"
    search_url: str = "http://localhost:9200"
    search_index: str = "items"
    # Put in front of every Kafka topic, group and transaction, and every Redis channel, so
    # that several installations (or tests) can share a server.
    kafka_prefix: str = ""
    # Modules served by this process, as a JSON list. Empty means all of them.
    modules: list[str] = []
    item_cache_enabled: bool = True  # turned off only to measure what the cache gains
    item_cache_ttl_seconds: int = Field(default=60, ge=10)
    bid_strategy: Literal["pessimistic", "optimistic", "lua"] = "pessimistic"
    # "direct": this process handles the bids. "kafka": the sequencer worker does.
    ingest_mode: Literal["direct", "kafka"] = "direct"
    ingest_workers: int = Field(default=16, ge=1)
    ingest_capacity: int = Field(default=1000, ge=1)  # bids waiting in one process
    ingest_auction_capacity: int = Field(default=200, ge=1)  # of these, for one auction
    # Bids that one process works on at once, waiting ones included. More are refused before
    # they cost any work.
    ingest_max_active: int = Field(default=150, ge=1)
    ingest_auction_active: int = Field(default=100, ge=1)  # of these, for one auction
    ingest_reply_seconds: float = Field(default=5, gt=0)  # how long to wait for the sequencer
    # A bid in the last `window` seconds adds `extension` seconds, up to `max_total` in all.
    anti_snipe_window_seconds: int = Field(default=30, ge=0)
    anti_snipe_extension_seconds: int = Field(default=30, ge=0)
    anti_snipe_max_total_seconds: int = Field(default=600, ge=0)
    # Token buckets for bidding: burst size and tokens per second.
    bid_user_burst: int = Field(default=10, ge=1)
    bid_user_per_second: float = Field(default=5, gt=0)
    bid_ip_burst: int = Field(default=100, ge=1)
    bid_ip_per_second: float = Field(default=50, gt=0)
    # Live updates: the shortest time between two updates to one watcher, how often to compare
    # with the database, and how many watchers one process accepts.
    live_min_interval_ms: int = Field(default=100, ge=0)
    live_resync_seconds: float = Field(default=10, gt=0)
    live_max_watchers: int = Field(default=10_000, ge=1)
    # Do the background work inside the API process, without Kafka. For one small installation.
    local_workers: bool = False
    # The header in which a trusted proxy puts the address of the client. Empty: use the peer.
    client_ip_header: str = ""
    # Prometheus reads /metrics here, on a port of its own. 0: off.
    metrics_port: int = Field(default=0, ge=0)
    # No default: a guessable signing key would let anyone mint an admin token.
    jwt_secret: str = Field(min_length=32)
    jwt_ttl_minutes: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
