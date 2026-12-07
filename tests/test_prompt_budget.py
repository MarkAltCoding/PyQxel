"""Keeping a report's prompt within what Claude reads at once (``app/ai/prompt_budget.py``)."""

import asyncio
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel, SecretStr

from app.ai import prompt_budget
from app.ai.prompt_budget import (
    estimate_tokens,
    fit_prompt,
    fit_to_window,
    token_limit,
)
from app.models.news import NewsHeadline
from app.models.security_facts import CandidateEvents

ARTICLE = "Revenue rose as the company sold more of its products abroad. " * 60


class Row(BaseModel):
    symbol: str
    figures: str = "1.23,4.56,7.89,10.11,12.13,14.15,16.17,18.19"


class Context(BaseModel):
    candidate_events: list[CandidateEvents]
    competitor_figures: list[Row]
    candidates: list[Row]
    notice: str | None = None


def _events(symbol: str, articles: int = 3) -> CandidateEvents:
    return CandidateEvents(
        symbol=symbol,
        headlines=[
            NewsHeadline(
                published_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                source="Wire",
                headline=f"{symbol} news {index}",
                summary="A short summary.",
                text=ARTICLE,
            )
            for index in range(articles)
        ],
    )


def _context(companies: int = 20) -> Context:
    symbols = [f"S{index:02d}" for index in range(companies)]
    return Context(
        candidate_events=[_events(symbol) for symbol in symbols],
        competitor_figures=[Row(symbol=f"C{index}") for index in range(50)],
        candidates=[Row(symbol=symbol) for symbol in symbols],
    )


def _render(context: Context) -> str:
    return context.model_dump_json()


def _tokens(context: Context) -> int:
    return estimate_tokens(
        len(_render(context)), prompt_budget.article_characters(context, "candidate_events")
    )


def _texts(context: Context) -> list[bool]:
    return [any(h.text for h in e.headlines) for e in context.candidate_events]


def test_a_prompt_that_fits_is_left_whole() -> None:
    context = _context()
    assert fit_prompt(context, _tokens, _tokens(context), "candidate_events", ()) is context


def test_article_texts_go_first_from_the_least_likely() -> None:
    context = _context()
    budget = _tokens(context) - 2000
    fitted = fit_prompt(
        context, _tokens, budget, "candidate_events", ("competitor_figures", "candidates")
    )
    assert _tokens(fitted) <= budget
    texts = _texts(fitted)
    kept = texts.index(False)
    # The first companies keep their articles, every one after the first cut lost them.
    assert all(texts[:kept]) and not any(texts[kept:])
    assert kept > 10
    assert len(fitted.candidate_events) == 20
    assert fitted.competitor_figures == context.competitor_figures
    assert fitted.notice is not None and "article texts of the" in fitted.notice
    assert "1,000,000 tokens" in fitted.notice


def test_then_whole_news_and_then_table_rows() -> None:
    context = _context()
    without_texts = context.model_copy(
        update={
            "candidate_events": [prompt_budget._without_texts(e) for e in context.candidate_events]
        }
    )
    budget = _tokens(without_texts) - 500
    fitted = fit_prompt(
        context, _tokens, budget, "candidate_events", ("competitor_figures", "candidates")
    )
    assert _tokens(fitted) <= budget
    assert not any(_texts(fitted))
    assert 0 < len(fitted.candidate_events) < 20
    assert [e.symbol for e in fitted.candidate_events] == [
        e.symbol for e in context.candidate_events[: len(fitted.candidate_events)]
    ]
    assert fitted.candidates == context.candidates
    assert fitted.notice is not None and "the news and filings of" in fitted.notice


def test_the_limit_keeps_room_for_the_answer_and_searches() -> None:
    assert token_limit() == 1_000_000 - 64_000 - 10_000
    assert token_limit(web_search=True) == token_limit() - 50_000
    assert token_limit(outside=True) == token_limit() - 40_000


def test_an_estimate_over_the_limit_is_kept_whole_when_the_count_fits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The estimate errs high; the count, where there is a key, decides, so nothing is cut
    that would have fit."""
    context = _context()
    estimated = _tokens(context)
    monkeypatch.setattr(prompt_budget, "token_limit", lambda *_: estimated - 1000)

    async def count(text: str, api_key: SecretStr) -> int:
        return round(len(text) / 3)

    monkeypatch.setattr(prompt_budget, "count_tokens", count)
    fitted = asyncio.run(
        fit_to_window(
            context,
            _render,
            events="candidate_events",
            tables=("competitor_figures", "candidates"),
            web_search=False,
            api_key=SecretStr("sk-ant-test"),
        )
    )
    assert fitted.context is context
    assert fitted.counted and fitted.tokens == round(len(_render(context)) / 3)


def test_a_counted_prompt_over_the_limit_is_trimmed_just_under_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _context()
    counts: list[int] = []

    async def count(text: str, api_key: SecretStr) -> int:
        counts.append(round(len(text) / 2.2))
        return counts[-1]

    limit = round(len(_render(context)) / 2.2) - 3000
    monkeypatch.setattr(prompt_budget, "token_limit", lambda *_: limit)
    monkeypatch.setattr(prompt_budget, "count_tokens", count)
    fitted = asyncio.run(
        fit_to_window(
            context,
            _render,
            events="candidate_events",
            tables=("competitor_figures", "candidates"),
            web_search=True,
            api_key=SecretStr("sk-ant-test"),
        )
    )
    assert fitted.counted and fitted.tokens <= limit
    # Little more than the overflow is taken: most of the articles stay.
    assert fitted.tokens > limit - 3000
    assert sum(_texts(fitted.context)) > 10
    assert len(counts) <= prompt_budget.MAX_COUNTS + 1


def test_without_a_key_the_estimate_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context()

    async def count(text: str, api_key: SecretStr) -> int:
        raise AssertionError("nothing is counted without a key")

    monkeypatch.setattr(prompt_budget, "count_tokens", count)
    limit = _tokens(context) - 2000
    monkeypatch.setattr(prompt_budget, "token_limit", lambda *_: limit)
    fitted = asyncio.run(
        fit_to_window(
            context,
            _render,
            events="candidate_events",
            tables=("competitor_figures", "candidates"),
            web_search=False,
            outside=True,
        )
    )
    assert not fitted.counted and fitted.tokens <= limit
    assert fitted.context.notice is not None


def test_a_failed_count_falls_back_to_the_estimate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _context()

    async def count(text: str, api_key: SecretStr) -> None:
        return None

    monkeypatch.setattr(prompt_budget, "count_tokens", count)
    limit = _tokens(context) - 2000
    monkeypatch.setattr(prompt_budget, "token_limit", lambda *_: limit)
    fitted = asyncio.run(
        fit_to_window(
            context,
            _render,
            events="candidate_events",
            tables=(),
            web_search=False,
            api_key=SecretStr("sk-ant-test"),
        )
    )
    assert not fitted.counted and fitted.tokens <= limit
