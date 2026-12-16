"""A nightly refresh run whole waits out Finnhub's per-minute limit rather than leave a
stock out, on a fake clock: a stock refused at the limit is asked again each minute for as
long as it takes, and only half an hour of nothing but refusals, which no minute's limit
explains, leaves the stocks still refused out."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest

from app.data import screener_metrics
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
