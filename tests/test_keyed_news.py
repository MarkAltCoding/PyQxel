"""Company and market news from Financial Modeling Prep (a paid plan's) and EODHD (its
free plan's too), after Finnhub and Tiingo and before Alpha Vantage. FMP's answers follow
its documentation and are untested against a paid key; EODHD's follow its free plan's
answer of December 9, 2026."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.cache import configure_cache
from app.core.clock import MARKET_ZONE
from app.core.credentials import ProviderKeys, use_provider_keys
from app.data import fetcher, kept, markets, news
from app.data.fetcher import ProviderPlanError
from app.data.news import fetch_company_news


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    configure_cache(None)
    fetcher._recalled.clear()
    news.clear_news_memory()
    yield
    use_provider_keys(ProviderKeys())


def _keys(**names: str) -> None:
    secrets: dict[str, Any] = {name: SecretStr(value) for name, value in names.items()}
    use_provider_keys(ProviderKeys(**secrets))


def _new_york(hours_ago: float) -> str:
    """A moment as FMP writes it: New York time, with no offset."""
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.astimezone(MARKET_ZONE).strftime("%Y-%m-%d %H:%M:%S")


def _utc(hours_ago: float) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.isoformat(timespec="seconds")


def _fmp_articles() -> list[dict[str, Any]]:
    """FMP's answer, its times set when a test runs, not when the module loads, since a long
    run would leave them hours older than written."""
    return [
        {"symbol": "BRK.B", "publishedDate": _new_york(3), "publisher": "Reuters",
         "title": "Berkshire buys more", "image": "", "site": "reuters.com",
         "text": "<p>Berkshire said it bought more.</p>", "url": "https://reuters.com/a"},
        {"symbol": "BRK.B", "publishedDate": _new_york(24 * 30), "publisher": "Reuters",
         "title": "Too old", "site": "reuters.com", "text": "", "url": "https://reuters.com/b"},
    ]  # fmt: skip


def _eodhd_articles() -> list[dict[str, Any]]:
    """EODHD's answer, its times set when a test runs."""
    return [
        {"date": _utc(2), "title": "Apple unveils new chips", "content": "Apple said " + "x " * 400,
         "link": "https://www.example.com/a", "symbols": ["AAPL.US", "BRK-B.US"],
         "tags": ["TECHNOLOGY"], "sentiment": {"polarity": 0.8, "neg": 0, "neu": 0.5, "pos": 0.5}},
        {"date": _utc(1), "title": "Apple Unveils New Chips", "content": "Syndicated.",
         "link": "https://example.org/b", "symbols": ["AAPL.US"], "sentiment": {}},
    ]  # fmt: skip


def test_a_paid_fmp_plan_gives_a_companys_news_in_new_york_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, dict[str, str]]] = []

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append((path, params))
        return _fmp_articles()

    monkeypatch.setattr(kept, "fmp_get", fake_fmp)
    _keys(fmp="f")

    found = asyncio.run(fetch_company_news("BRK-B"))

    assert found.provider == "fmp"
    assert [article.headline for article in found.articles] == ["Berkshire buys more"]
    article = found.articles[0]
    assert article.source == "Reuters" and article.tickers == ["BRK-B"]
    assert article.summary == "Berkshire said it bought more."
    hours_ago = (datetime.now(timezone.utc) - article.published_at).total_seconds() / 3600
    assert 2.9 < hours_ago < 3.1
    assert asked == [
        (
            "news/stock",
            {
                "symbols": "BRK.B",
                "from": found.start.isoformat(),
                "to": found.end.isoformat(),
                "limit": "250",
                "page": "0",
            },
        )
    ]


def test_eodhds_free_news_stands_in_after_fmps_refusal_with_its_sentiment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        raise ProviderPlanError("Restricted Endpoint")

    async def fake_eodhd(
        path: str, params: dict[str, str], api_key: str, client: Any = None
    ) -> Any:
        asked.append(path)
        assert params["s"] == "AAPL.US"
        return _eodhd_articles()

    monkeypatch.setattr(kept, "fmp_get", fake_fmp)
    monkeypatch.setattr(kept, "eodhd_get", fake_eodhd)
    _keys(fmp="f", eodhd="e")

    found = asyncio.run(fetch_company_news("AAPL"))

    assert found.provider == "eodhd" and asked == ["news/stock", "news"]
    assert [article.headline for article in found.articles] == ["Apple unveils new chips"]
    article = found.articles[0]
    assert article.source == "example.com" and article.tickers == ["AAPL", "BRK-B"]
    assert article.sentiment == 0.8
    assert article.summary is not None and len(article.summary) <= 601


def test_fmp_stands_in_for_market_news_but_deals(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def fake_fmp(path: str, params: dict[str, str], api_key: str, client: Any) -> Any:
        asked.append(path)
        return [{**_fmp_articles()[0], "symbol": None}]

    monkeypatch.setattr(kept, "fmp_get", fake_fmp)
    _keys(fmp="f")

    crypto = asyncio.run(markets.fetch_any_market_news("crypto"))
    assert crypto.provider == "fmp" and len(crypto.articles) == 1
    assert crypto.articles[0].tickers is None
    assert asked == ["news/crypto-latest"]
    with pytest.raises(fetcher.ProviderNotConfiguredError):
        asyncio.run(markets.fetch_any_market_news("merger"))
