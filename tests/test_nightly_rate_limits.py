"""A nightly refresh run whole waits out Finnhub's per-minute limit rather than leave a
stock out, on a fake clock: a stock refused at the limit is asked again each minute for as
long as it takes, and only half an hour of nothing but refusals, which no minute's limit
explains, leaves the stocks still refused out."""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from fakeredis import FakeAsyncRedis
from pydantic import SecretStr

from app.core.cache import KEY_PREFIX, configure_cache, track_commands
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import fetcher, screener_metrics
from app.data.fetcher import FinnhubRateLimitError
from app.data.pacing import RequestPacer
from tests.test_picks_rate_limits import VirtualLoop


class _NoPacing(RequestPacer):
    """A pacer that never waits, so the fake clock moves only for the limit."""

    async def wait(self) -> None:
        return None


def _finnhub(
    monkeypatch: pytest.MonkeyPatch, refuses_until: float
) -> tuple[list[tuple[str, float]], Callable[[], float]]:
    """Patch Finnhub to refuse every request at its limit until ``refuses_until`` seconds
    on the loop's clock, then answer; return the requests sent with when, and the clock."""
    sent: list[tuple[str, float]] = []

    def now() -> float:
        return asyncio.get_running_loop().time()

    async def fake_get(path: str, params: dict[str, str], key: str, client: Any) -> Any:
        sent.append((params["symbol"], now()))
        if now() < refuses_until:
            raise FinnhubRateLimitError("API limit reached.", retry_after=None)
        return {"c": 100.0}

    monkeypatch.setattr(screener_metrics, "RequestPacer", _NoPacing)
    monkeypatch.setattr(screener_metrics, "finnhub_key", lambda: "a-finnhub-key")
    monkeypatch.setattr(screener_metrics, "finnhub_get", fake_get)
    monkeypatch.setattr(screener_metrics, "FINNHUB_WORKERS", 2)
    return sent, now


def _run(symbols: list[str]) -> tuple[dict[str, float], float]:
    """Fetch quotes for ``symbols`` on the virtual clock; what was found, and the minutes
    it took."""
    loop = VirtualLoop()

    async def fetch() -> tuple[dict[str, float], float]:
        found = await screener_metrics.fetch_quote_prices(symbols)
        return found, asyncio.get_running_loop().time() / 60

    try:
        return loop.run_until_complete(fetch())
    finally:
        loop.close()


def test_a_refused_stock_is_asked_again_each_minute_until_finnhub_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refused for twelve minutes, four times what the refresh once waited before leaving a
    stock out, every stock is still fetched once the limit lets them through, each refusal
    a minute after the last."""
    sent, _ = _finnhub(monkeypatch, refuses_until=12 * 60)

    found, minutes = _run(["AAPL", "MSFT", "NVDA"])

    assert found == {"AAPL": 100.0, "MSFT": 100.0, "NVDA": 100.0}
    assert 12 <= minutes < 14
    aapl = [moment for symbol, moment in sent if symbol == "AAPL"]
    assert len(aapl) == 13, "asked once a minute while refused, then answered"
    assert all(later - earlier == 60 for earlier, later in zip(aapl, aapl[1:]))


def test_only_half_an_hour_of_nothing_but_refusals_leaves_stocks_out(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A key Finnhub refuses for good, as one spent elsewhere or at a daily cap, does not
    hold the refresh forever: after :data:`FINNHUB_REFUSED_MINUTES` of refusals the stocks
    still refused are left out, each named in a warning."""
    _finnhub(monkeypatch, refuses_until=float("inf"))
    limit = screener_metrics.FINNHUB_REFUSED_MINUTES

    with caplog.at_level(logging.WARNING, logger=screener_metrics.logger.name):
        found, minutes = _run(["AAPL", "MSFT", "NVDA"])

    assert found == {}
    assert limit <= minutes < limit + 2
    left_out = [record.getMessage() for record in caplog.records]
    assert len(left_out) == 3 and all(f"{limit} minutes" in line for line in left_out)


def test_an_answer_now_and_then_keeps_the_refresh_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The half hour counts from Finnhub's last answer, not from the first refusal: a
    stock refused for longer than that is still fetched while other answers come through."""
    sent, now = _finnhub(monkeypatch, refuses_until=0)
    limit = screener_metrics.FINNHUB_REFUSED_MINUTES

    async def fake_get(path: str, params: dict[str, str], key: str, client: Any) -> Any:
        sent.append((params["symbol"], now()))
        # STUCK is refused for 45 minutes; the others answer, one every ten minutes.
        if params["symbol"] == "STUCK" and now() < (limit + 15) * 60:
            raise FinnhubRateLimitError("API limit reached.", retry_after=None)
        if params["symbol"] != "STUCK":
            await asyncio.sleep(10 * 60)
        return {"c": 50.0}

    monkeypatch.setattr(screener_metrics, "finnhub_get", fake_get)

    found, minutes = _run(["STUCK", "A", "B", "C", "D", "E", "F"])

    assert found["STUCK"] == 50.0 and len(found) == 7
    assert minutes >= limit + 15


@pytest.mark.asyncio
async def test_a_burst_counts_its_requests_in_redis_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hosted Redis bills every command, and a full refresh asks Finnhub about more than
    11,000 securities, 51 a burst: a burst's requests are all counted against the key's
    minute, which the user's own pages share, with one command and not one each. The
    commands sent are the ones its cost counts."""
    redis = FakeAsyncRedis(decode_responses=True)
    commands: list[str] = []
    send: Callable[..., Any] = redis.execute_command

    async def counted(*args: Any, **options: Any) -> Any:
        commands.append(str(args[0]))
        return await send(*args, **options)

    def answer(request: httpx2.Request) -> httpx2.Response:
        payload = {"metric": {"marketCapitalization": 1000.0}}
        return httpx2.Response(200, json=payload, headers={"X-Ratelimit-Limit": "60"})

    real = httpx2.AsyncClient
    monkeypatch.setattr(redis, "execute_command", counted)
    monkeypatch.setattr(
        httpx2, "AsyncClient", lambda **_: real(transport=httpx2.MockTransport(answer))
    )
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)
    configure_cache(redis, memory=True)
    fetcher.clear_alpha_vantage_memory()
    use_provider_keys(ProviderKeys(finnhub=SecretStr("finnhub-key-1")))
    symbols = [f"S{number}" for number in range(40)]
    try:
        with track_commands() as cached:
            burst = await screener_metrics.fetch_metrics_burst(symbols, "stock", 40, {})
        sent = await fetcher.finnhub_sent_this_minute("finnhub-key-1")
    finally:
        configure_cache(None)
        fetcher.clear_alpha_vantage_memory()

    assert len(burst.found) == 40 and sent == 40
    assert commands.count("INCRBY") == 1
    # The count and its expiry, the plan's limit, and whether the key is paused, which
    # each worker may ask before the first answer; the last is the test's own look.
    assert cached.sent == len(commands) - 1 <= 3 + screener_metrics.FINNHUB_WORKERS


@pytest.mark.asyncio
async def test_requests_counted_ahead_are_counted_in_the_minute_they_are_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Those a new minute finds unsent count against that minute, as Finnhub counts them;
    the user's own requests see them all; and past the limit each is refused as before."""
    moment = [60_000_000.0]
    monkeypatch.setattr(time, "time", lambda: moment[0])
    monkeypatch.setattr(fetcher, "shared_pacer", lambda name, rate: _NoPacing(60))
    configure_cache(None)
    fetcher.clear_alpha_vantage_memory()
    key, first = "finnhub-key-2", int(moment[0] // 60)
    digest = fetcher._key_digest(key)
    counts = fetcher._finnhub_counts
    try:
        with fetcher.finnhub_counted_ahead(key, 40, 40):
            for _ in range(30):
                await fetcher._finnhub_slot(key)
            assert counts[digest, first] == 40
            moment[0] += 60
            for _ in range(10):
                await fetcher._finnhub_slot(key)
            assert counts[digest, first + 1] == 10
            # More than were expected are counted one at a time, and another key's apart.
            await fetcher._finnhub_slot(key)
            assert counts[digest, first + 1] == 11
            await fetcher._finnhub_slot("another-key")
            assert counts[digest, first + 1] == 11
        # The user's own pages used most of this minute, so the rest of it is all there is.
        limit = fetcher.FINNHUB_REQUESTS_PER_MINUTE
        counts[digest, first + 1] = limit - 5
        with fetcher.finnhub_counted_ahead(key, 40, 40):
            for _ in range(5):
                await fetcher._finnhub_slot(key)
            with pytest.raises(FinnhubRateLimitError):
                await fetcher._finnhub_slot(key)
    finally:
        fetcher.clear_alpha_vantage_memory()


@pytest.mark.asyncio
async def test_a_pause_is_noticed_at_once_here_and_soon_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not being paused is taken as so for a few seconds, but a pause this server records
    holds from that moment, and another server's from the next time Redis is asked."""
    clock = [1000.0]
    monkeypatch.setattr(fetcher, "_now", lambda: clock[0])
    redis = FakeAsyncRedis(decode_responses=True)
    configure_cache(redis)
    fetcher.clear_alpha_vantage_memory()
    try:
        assert await fetcher._paused("finnhub:paused:here") is None
        await fetcher._remember("finnhub:paused:here", 60)
        assert await fetcher._paused("finnhub:paused:here") is not None

        assert await fetcher._paused("finnhub:paused:there") is None
        await redis.set(KEY_PREFIX + "finnhub:paused:there", repr(time.time() + 60))
        clock[0] += fetcher.NOT_PAUSED_SECONDS + 0.1
        assert await fetcher._paused("finnhub:paused:there") is not None
    finally:
        configure_cache(None)
        fetcher.clear_alpha_vantage_memory()
