"""Brief article summaries: the articles read for picks and reviews written up in about 160
words instead of about 650, so the same articles take a quarter of the prompt."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai import articles as reader
from app.api.v1.endpoints import picks
from app.api.v1.endpoints.picks import _request_key
from app.main import app
from app.models.picks import PicksContext, PicksRequest
from app.stats.evidence import (
    BRIEF_ARTICLE_CHARS,
    CANDIDATE_ARTICLE_CHARS,
    candidate_article_chars,
)
from tests.test_picks import PICKS, screener  # noqa: F401

client = TestClient(app)


def test_brief_write_ups_are_a_quarter_of_full_ones() -> None:
    assert candidate_article_chars(False) == CANDIDATE_ARTICLE_CHARS
    assert candidate_article_chars(True) == BRIEF_ARTICLE_CHARS
    assert CANDIDATE_ARTICLE_CHARS == 4 * BRIEF_ARTICLE_CHARS


def test_brief_picks_are_never_reused_for_full_ones() -> None:
    full = PicksRequest()
    assert _request_key(full, None) != _request_key(
        full.model_copy(update={"brief_articles": True}), None
    )
    assert _request_key(full, None) == _request_key(PicksRequest(), None)


class _Stream:
    async def __aenter__(self) -> "_Stream":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get_final_message(self) -> Any:
        return SimpleNamespace(stop_reason="end_turn", content=[])


def _system(max_chars: int) -> str:
    asked: dict[str, Any] = {}

    def stream(**kwargs: Any) -> _Stream:
        asked.update(kwargs)
        return _Stream()

    fake = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    asyncio.run(reader._read(fake, ["https://example.com/a"], max_chars))  # type: ignore[arg-type]
    return str(asked["system"])


def test_the_reader_is_asked_for_a_brief_summary_or_every_fact() -> None:
    brief = _system(BRIEF_ARTICLE_CHARS)
    full = _system(CANDIDATE_ARTICLE_CHARS)
    assert reader.BRIEF_SCOPE in brief and "at most 142 words" in brief
    assert reader.FULL_SCOPE in full and "at most 571 words" in full
    assert "{" not in brief and "{" not in full


def test_picks_always_read_their_articles_briefly(
    screener: list[PicksContext],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lengths: list[int] = []
    original = picks._candidate_events

    async def spy(*args: Any, **kwargs: Any) -> Any:
        lengths.append(args[4] if len(args) > 4 else kwargs.get("article_chars", 0))
        return await original(*args, **kwargs)

    monkeypatch.setattr(picks, "_candidate_events", spy)
    assert client.post(PICKS, json={"brief_articles": True}).status_code == 200
    assert client.post(PICKS, json={}).status_code == 200
    # Every list does since Session 3b; older apps may still send brief_articles.
    assert lengths == [BRIEF_ARTICLE_CHARS, BRIEF_ARTICLE_CHARS]
