"""The fetcher's in-memory caches stay bounded on a long-running server."""

import time
from typing import cast

import pytest

from app.data import fetcher
from app.models.quote import Quote


def test_the_quote_cache_drops_stale_then_oldest_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetcher, "QUOTE_CACHE_SIZE", 3)
    now = time.monotonic()
    quote = cast(Quote, object())
    fetcher._quote_cache.update(
        {
            ("fmp", "OLD"): (now - 60, quote),
            ("fmp", "A"): (now - 2, quote),
            ("fmp", "B"): (now - 1, quote),
            ("fmp", "C"): (now, quote),
            ("fmp", "D"): (now, quote),
        }
    )

    fetcher._prune_quotes()

    assert list(fetcher._quote_cache) == [("fmp", "B"), ("fmp", "C"), ("fmp", "D")]
