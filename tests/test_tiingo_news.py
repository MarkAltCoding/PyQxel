"""Company and market news from Tiingo's News API, a paid plan's, between Finnhub and
Alpha Vantage. Its answers follow Tiingo's documentation; untested against a paid key."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from app.core.cache import configure_cache
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import fetcher, markets, news, tiingo_news
from app.data.news import NewsNotConfiguredError, fetch_company_news

REAL_CLIENT = httpx2.AsyncClient


@pytest.fixture(autouse=True)
def tiingo_only() -> Iterator[None]:
    configure_cache(None)
    fetcher._recalled.clear()
    news.clear_news_memory()
    use_provider_keys(ProviderKeys(tiingo=SecretStr("tiingo-key")))
    yield
    use_provider_keys(ProviderKeys())
    fetcher._recalled.clear()


def _stamp(hours_ago: float) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.isoformat().replace("+00:00", "Z")


ARTICLES = [
    {
        "id": 1,
        "title": "Apple unveils new chips",
        "url": "https://example.com/a",
        "description": "<p>Apple said its chips are faster.</p>",
        "publishedDate": _stamp(2),
        "source": "example.com",
        "tickers": ["aapl", "brk.b"],
        "tags": ["Technology"],
    },
    {
        # The same story syndicated later: only the earliest copy is kept.
        "id": 2,
        "title": "Apple Unveils New Chips",
        "url": "https://example.org/b",
        "publishedDate": _stamp(1),
        "source": "example.org",
        "tickers": ["aapl"],
    },
    {"id": 3, "title": "No link", "url": "", "publishedDate": _stamp(1)},
    {"id": 4, "title": "Too old", "url": "https://x.com", "publishedDate": _stamp(24 * 40)},
]


def test_a_paid_tiingo_plan_gives_a_companys_news_without_finnhub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, dict[str, str]]] = []

    async def fake_get(path: str, params: dict[str, str], api_key: str) -> Any:
        asked.append((path, params))
        return ARTICLES

    monkeypatch.setattr(tiingo_news, "tiingo_get", fake_get)
    found = asyncio.run(fetch_company_news("AAPL"))

    assert found.provider == "tiingo"
    assert [a.headline for a in found.articles] == ["Apple unveils new chips"]
    article = found.articles[0]
    assert article.summary == "Apple said its chips are faster."
    assert article.tickers == ["AAPL", "BRK-B"] and article.source == "example.com"
    assert asked[0][0] == "tiingo/news" and asked[0][1]["tickers"] == "aapl"
    assert asked[0][1]["startDate"] == found.start.isoformat()


def test_a_free_tiingo_plans_refusal_is_remembered_and_names_the_keys_that_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tiingo's free plan answers 403, "You do not have permission to access the News
    API" (December 9, 2026): a plan's refusal, not a rejected key, asked once a day."""
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            403, json={"detail": "You do not have permission to access the News API"}
        )

    monkeypatch.setattr(
        "app.data.fetcher.httpx2.AsyncClient",
        lambda **kwargs: REAL_CLIENT(transport=httpx2.MockTransport(handler)),
    )
    for symbol in ("AAPL", "MSFT"):
        with pytest.raises(
            NewsNotConfiguredError, match="Tiingo, Financial Modeling Prep, or Alpha Vantage"
        ):
            asyncio.run(fetch_company_news(symbol))
    assert len(sent) == 1


def test_tiingo_stands_in_for_the_general_markets_news_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get(path: str, params: dict[str, str], api_key: str) -> Any:
        assert "tickers" not in params
        return ARTICLES

    monkeypatch.setattr(tiingo_news, "tiingo_get", fake_get)
    general = asyncio.run(markets.fetch_any_market_news("general"))
    assert general.provider == "tiingo" and len(general.articles) == 1
    assert asyncio.run(tiingo_news.fetch_market_news("merger", datetime.now(timezone.utc))) is None
