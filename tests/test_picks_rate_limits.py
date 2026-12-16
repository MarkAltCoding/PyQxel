"""A list or prompt made in the background waits out every provider's limit rather than
leave data out, on a fake clock: Finnhub refuses past 30 requests a second and 60 a
minute and now and then for no reason, and EDGAR refuses past ten a second and some
requests several times running, as both did in the Dec 14, 2026 background runs."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import picks as picks_route
from app.data import fetcher, pacing
from app.data.alternative import fetch_company_filings
from app.data.fetcher import ProviderNotConfiguredError
from app.db.users import User
from app.jobs import nightly as job
from app.main import app
from app.models.screener import ScreenedStock
from tests.test_nightly_refresh import (  # noqa: F401 (encryption is a fixture)
    FINNHUB,
    _headers,
    _key_for,
    encryption,
)
from tests.test_picks import _store
from tests.test_screener_api import _stock

client = TestClient(app)
pytestmark = pytest.mark.usefixtures("real_auth", "encryption")
URL = "/api/v1/picks/background"

SECTORS = ["Technology", "Finance", "Health Care", "Energy", "Industrials", "Utilities"]
STOCKS: list[ScreenedStock] = [
    _stock(
        f"S{rank:03d}",
        rank,
        sector=SECTORS[rank % len(SECTORS)],
        pe_ratio=5.0 + rank % 37,
        momentum_12_1=((rank * 7) % 41) / 40,
        volatility=0.1 + ((rank * 3) % 29) / 50,
        fcf_yield=((rank * 5) % 13) / 100,
        return_on_equity=((rank * 11) % 31) / 100,
        revenue_growth=((rank * 13) % 23) / 50,
        return_1m=((rank * 17) % 19) / 100 - 0.05,
    )
    for rank in range(1, 151)
]

EPOCH = 1_800_000_007.0
"""Where the fake clock starts, seven seconds into a minute."""


class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to its next timer whenever nothing else is ready,
    so hours of waiting pass at once."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0

    def time(self) -> float:
        return self.now

    async def shutdown_default_executor(self, timeout: float | None = None) -> None:
        # Its timeout would pass at once on this clock.
        await super().shutdown_default_executor(None)

    def _run_once(self) -> None:
        scheduled: list[Any] = self._scheduled  # type: ignore[attr-defined]
        if not self._ready and scheduled:  # type: ignore[attr-defined]
            self.now = max(self.now, scheduled[0].when())
        super()._run_once()  # type: ignore[misc]


class FakeClock:
    """``time`` as the fetchers read it, from the virtual loop's clock."""

    def __init__(self) -> None:
        self.loop: VirtualLoop | None = None

    def time(self) -> float:
        return EPOCH + (self.loop.now if self.loop else 0.0)

    def monotonic(self) -> float:
        return self.loop.now if self.loop else time.monotonic()

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class FakeProviders:
    """Finnhub and EDGAR answering with their limits, on the virtual clock."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.finnhub: list[float] = []
        self.edgar: list[float] = []
        self.refused: Counter[str] = Counter()
        self.answered: Counter[str] = Counter()
        self.edgar_tries: Counter[str] = Counter()

    def _response(self, url: str, status: int, body: Any) -> httpx2.Response:
        headers = {"X-Ratelimit-Limit": "60"} if "finnhub" in url else {}
        return httpx2.Response(
            status, json=body, headers=headers, request=httpx2.Request("GET", url)
        )

    async def get(self, url: str, params: Any = None, **kwargs: Any) -> httpx2.Response:
        await asyncio.sleep(0.05)
        now = self.clock.time()
        path = str(url).split("/api/v1/")[-1]
        if "finnhub" in str(url):
            symbol = (params or {}).get("symbol", "")
            minute = [t for t in self.finnhub if int(t // 60) == int(now // 60)]
            second = [t for t in self.finnhub if now - t < 1.0]
            self.finnhub.append(now)
            # Past its limits, and once in a while for no reason it says.
            if len(second) >= 30 or len(minute) >= 60 or len(self.finnhub) % 47 == 0:
                self.refused[f"finnhub:{path}"] += 1
                return self._response(str(url), 429, {"error": "API limit reached."})
            self.answered[f"{path}:{symbol}"] += 1
            if path == "stock/insider-transactions":
                return self._response(str(url), 200, {"data": []})
            if path == "stock/peers":
                return self._response(str(url), 200, [symbol, "S001"])
            return self._response(str(url), 200, [])
        if "sec.gov" in str(url):
            second = [t for t in self.edgar if now - t < 1.0]
            self.edgar.append(now)
            self.edgar_tries[str(url)] += 1
            # Past ten a second, and one company refused five times running.
            stubborn = "CIK0000000007" in str(url) and self.edgar_tries[str(url)] <= 5
            if len(second) >= 10 or stubborn:
                self.refused["edgar"] += 1
                return self._response(str(url), 429, {})
            self.answered[str(url)] += 1
            return self._response(str(url), 200, {"filings": {"recent": {}}})
        raise AssertionError(f"Unexpected request to {url}")


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProviders]:
    clock = FakeClock()
    fake = FakeProviders(clock)

    async def get(self: httpx2.AsyncClient, url: Any, *args: Any, **kwargs: Any) -> Any:
        return await fake.get(str(url), *args, **kwargs)

    async def no_backdrop(*args: Any, **kwargs: Any) -> Any:
        raise ProviderNotConfiguredError("Not part of this test.")

    monkeypatch.setattr(httpx2.AsyncClient, "get", get)
    monkeypatch.setattr(fetcher, "time", clock)
    monkeypatch.setattr(pacing, "time", clock)
    monkeypatch.setattr(picks_route, "fetch_picks_backdrop", no_backdrop)
    # EDGAR is the fake here, so the real fetcher of filings asks it.
    monkeypatch.setattr(picks_route, "fetch_company_filings", fetch_company_filings)

    async def start() -> None:
        pass  # The test runs the job itself, on the fake clock.

    monkeypatch.setattr(picks_route, "start_background_job", start)
    yield fake


def _run_job(clock: FakeClock) -> float:
    """Run the nightly job's background lists on the virtual loop; the minutes it took."""

    def factory() -> VirtualLoop:
        clock.loop = VirtualLoop()
        return clock.loop

    with asyncio.Runner(loop_factory=factory) as runner:
        assert runner.run(job.run_background_picks_due()) == 1
    assert clock.loop is not None
    return clock.loop.now / 60


def test_a_background_prompt_waits_out_every_limit_and_leaves_nothing_out(
    user: User,
    providers: FakeProviders,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sec_user_agent", "PyQxel test@example.invalid")
    _store(STOCKS)
    key = _key_for(user)
    # The page's estimate of the wait was short; the run gathers everything anyway.
    body = {
        "request": {"profile": {"risk_tolerance": "moderate"}, "wait_seconds": 60},
        "estimated_seconds": 120,
        "kind": "prompt",
    }
    assert client.post(URL, headers=_headers(key, finnhub=FINNHUB), json=body).status_code == 200

    with caplog.at_level(logging.INFO):
        minutes = _run_job(providers.clock)

    status = client.get(URL, headers=_headers(key)).json()
    assert status["state"] == "done" and status["prompt_ready"], status
    skipped = [
        record.getMessage()
        for record in caplog.records
        if any(
            words in record.getMessage()
            for words in ("No news on", "A signal of", "No Finnhub peers", "No SEC filings")
        )
    ]
    assert skipped == [], skipped[:5]
    # Both providers refused some requests, and each was asked again until it answered.
    assert sum(v for k, v in providers.refused.items() if k.startswith("finnhub")) > 0
    assert providers.refused["edgar"] >= 5
    answered = providers.answered
    news = {k for k in answered if k.startswith("company-news:")}
    signals = {k for k in answered if k.startswith("stock/recommendation:")}
    assert len(news) >= 50 and len(signals) >= 100, (len(news), len(signals))
    for symbol in [k.split(":")[1] for k in signals]:
        assert (
            answered[f"stock/earnings:{symbol}"]
            and answered[f"stock/insider-transactions:{symbol}"]
        ), symbol
    assert any("CIK0000000007" in k for k in answered), "the stubborn company's filings came"
    # It took many minutes of Finnhub's limit, far past the 60 seconds asked for.
    assert minutes > 5
    exported = client.get(f"{URL}/prompt", headers=_headers(key)).json()
    events = exported["context"]["candidate_events"]
    assert events and all(event["news_articles"] is not None for event in events)


def test_requests_start_no_faster_than_each_providers_pace(
    providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a minute turns, the requests waiting for it start at Finnhub's pace, under its
    30 a second; EDGAR's start under the SEC's ten a second."""
    from app.data.sec_edgar import EDGAR_PER_SECOND, edgar_client, edgar_get
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sec_user_agent", "PyQxel test@example.invalid")
    monkeypatch.setattr(fetcher, "finnhub_minute_limit", lambda key: 900)

    async def run() -> None:
        with fetcher.finnhub_patience(600):
            await asyncio.gather(*(fetcher._finnhub_slot("busy-key") for _ in range(100)))
        async with edgar_client() as edgar:
            await asyncio.gather(
                *(edgar_get(edgar, f"https://data.sec.gov/{n}.json") for n in range(40))
            )

    def factory() -> VirtualLoop:
        providers.clock.loop = VirtualLoop()
        return providers.clock.loop

    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(run())
    assert providers.refused["edgar"] == 0
    starts = providers.edgar
    assert max(Counter(int(t) for t in starts).values()) <= EDGAR_PER_SECOND
    assert providers.clock.loop is not None
    # 100 Finnhub slots at 25 a second take at least four seconds.
    assert providers.clock.loop.now >= (100 - 1) / fetcher.FINNHUB_PER_SECOND
