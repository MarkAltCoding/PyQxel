"""Tests for the optional Redis cache and its fallback when Redis fails.

Redis is replaced with ``fakeredis`` so no test needs a server.
"""

import asyncio

import pytest
from fakeredis import FakeAsyncRedis
from pydantic import SecretStr
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core import cache
from app.core.cache import (
    KEY_PREFIX,
    cache_get,
    cache_increment,
    cache_set,
    close_cache,
    configure_cache,
    track_commands,
)
from app.core.config import Settings
from app.core.rate_limit import RateLimitExceeded, check_rate_limit, clear_local_counts

pytestmark = pytest.mark.asyncio


class BrokenRedis(FakeAsyncRedis):
    """A Redis client whose every command fails as if the server were down."""

    calls: int = 0

    async def execute_command(self, *args: object, **options: object) -> object:
        """Count the command and fail it."""
        BrokenRedis.calls += 1
        raise RedisConnectionError("Connection refused")


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    """Install an empty fake Redis as the cache."""
    client = FakeAsyncRedis(decode_responses=True)
    configure_cache(client)
    return client


async def test_set_then_get_round_trips(fake_redis: FakeAsyncRedis) -> None:
    """A stored value is read back under its key, namespaced in Redis."""
    await cache_set("info:AAPL", '{"symbol": "AAPL"}', ttl_seconds=60)

    assert await cache_get("info:AAPL") == '{"symbol": "AAPL"}'
    assert await fake_redis.get(KEY_PREFIX + "info:AAPL") == '{"symbol": "AAPL"}'


async def test_values_expire_after_their_ttl(fake_redis: FakeAsyncRedis) -> None:
    """Stored values carry the requested time to live, in milliseconds."""
    await cache_set("history:SPY:1y:1d", "[]", ttl_seconds=2.5)

    assert 0 < await fake_redis.pttl(KEY_PREFIX + "history:SPY:1y:1d") <= 2500


async def test_missing_key_is_a_miss(fake_redis: FakeAsyncRedis) -> None:
    """Keys never stored read as ``None``."""
    assert await cache_get("info:NOPE") is None


async def test_disabled_cache_skips_everything() -> None:
    """With caching off, stores are dropped and every read misses."""
    configure_cache(None)

    await cache_set("info:AAPL", "x", ttl_seconds=60)

    assert await cache_get("info:AAPL") is None


async def test_redis_failure_is_a_miss_and_pauses_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Redis error reads as a miss, and Redis is left alone until the pause ends."""
    BrokenRedis.calls = 0
    configure_cache(BrokenRedis())
    clock = [1_000.0]
    monkeypatch.setattr("app.core.cache.time.monotonic", lambda: clock[0])

    assert await cache_get("info:AAPL") is None
    assert BrokenRedis.calls == 1

    await cache_set("info:AAPL", "x", ttl_seconds=60)
    assert await cache_get("info:AAPL") is None
    assert BrokenRedis.calls == 1

    clock[0] += cache.RETRY_AFTER_SECONDS + 1
    await cache_set("info:AAPL", "x", ttl_seconds=60)
    assert BrokenRedis.calls == 2


async def test_client_is_created_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an explicit client, ``REDIS_URL`` decides whether caching is on."""
    await close_cache()
    monkeypatch.setattr(cache, "get_settings", lambda: Settings(redis_url=None))
    assert cache._get_client() is None

    await close_cache()
    url = SecretStr("redis://localhost:6390/0")
    monkeypatch.setattr(cache, "get_settings", lambda: Settings(redis_url=url))
    client = cache._get_client()
    assert client is not None
    options = client.connection_pool.connection_kwargs
    assert options["port"] == 6390
    # Hosted Redis drops idle connections: they are checked, and a dropped one retried.
    assert options["health_check_interval"] == cache.HEALTH_CHECK_INTERVAL_SECONDS
    # A refresh's tick comes each minute, and a ping before each would double its commands.
    assert cache.HEALTH_CHECK_INTERVAL_SECONDS > 60
    assert options["retry"].get_retries() == 1
    assert RedisConnectionError in options["retry_on_error"]

    await close_cache()
    assert cache._client is None


async def test_counters_expire_from_their_first_count(fake_redis: FakeAsyncRedis) -> None:
    """The first count sets the counter's expiry, so none is left to grow forever."""
    assert await cache_increment("finnhub:count:k:1", ttl_seconds=120) == 1
    assert await cache_increment("finnhub:count:k:1", ttl_seconds=120) == 2

    assert 0 < await fake_redis.pttl(KEY_PREFIX + "finnhub:count:k:1") <= 120_000


async def test_rate_limits_are_counted_in_memory_not_redis(fake_redis: FakeAsyncRedis) -> None:
    """A request's rate limit spends no Redis command."""
    clear_local_counts()
    now = 1_000_000.0

    await check_rate_limit("memory-user", 1, now=now)
    with pytest.raises(RateLimitExceeded):
        await check_rate_limit("memory-user", 1, now=now)
    assert await fake_redis.keys("*") == []


def test_the_memory_tier_serves_repeats_without_redis_and_lets_old_values_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import cache

    cache.configure_cache(None, memory=True)
    monkeypatch.setattr(cache, "MEMORY_MAX_BYTES", 10)
    clock = [100.0]
    monkeypatch.setattr("app.core.cache.time.monotonic", lambda: clock[0])
    try:
        asyncio.run(cache.cache_set("a", "12345", 60))
        asyncio.run(cache.cache_set("b", "67890", 60))
        assert asyncio.run(cache.cache_get("a")) == "12345"
        asyncio.run(cache.cache_set("c", "xyz", 60))  # Over 10: "b", least recent, goes.
        assert asyncio.run(cache.cache_get("b")) is None
        clock[0] += 61
        assert asyncio.run(cache.cache_get("a")) is None, "expired"
    finally:
        cache.configure_cache(None)


async def test_the_commands_sent_are_counted_as_a_host_bills_them(
    fake_redis: FakeAsyncRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every command sent within the block is counted, whichever task sends it, and nothing
    sent outside it; a shared attempt limit sends two, with no transaction around them,
    which a host bills as two more."""
    transactions: list[bool] = []
    pipeline = fake_redis.pipeline

    def watched(transaction: bool = True) -> object:
        transactions.append(transaction)
        return pipeline(transaction=transaction)

    monkeypatch.setattr(fake_redis, "pipeline", watched)
    await cache_set("before", "x", ttl_seconds=60)

    with track_commands() as cached:
        await asyncio.gather(cache_set("a", "x", ttl_seconds=60), cache_get("a"))
        assert cached.sent == 2
        assert await cache_increment("count", 60, 5) == 5
        assert cached.sent == 4, "the count, and its expiry the first time"
        assert await cache_increment("count", 60) == 6
        assert cached.sent == 5
        await check_rate_limit("someone", 5, shared=True)
        assert cached.sent == 7 and transactions == [False]
    await cache_get("a")

    assert cached.sent == 7
    assert 0 < await fake_redis.pttl(KEY_PREFIX + "count") <= 60_000
