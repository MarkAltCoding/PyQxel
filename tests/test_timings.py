"""The times shown before an AI report: estimates corrected by what recent runs took."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.db import timings
from app.db.timings import (
    claude_seconds,
    corrected_seconds,
    record_timing,
    timed,
    timed_writing,
    timing_factor,
    writing_estimate,
    writing_stage,
)
from app.stats.timing import FACTOR_RANGE, MIN_SAMPLES, correction, writing_seconds


def test_correction_needs_enough_runs_and_stays_in_range() -> None:
    assert correction([2.0] * (MIN_SAMPLES - 1)) == 1.0
    assert correction([1.5, 2.0, 2.5]) == 2.0
    assert correction([100.0] * 5) == FACTOR_RANGE[1]
    assert correction([0.01] * 5) == FACTOR_RANGE[0]
    # Nonsense ratios are left out.
    assert correction([0.0, float("inf"), 1.2, 1.2, 1.2]) == 1.2


def test_effort_and_whole_screener_lengthen_the_writing() -> None:
    medium = writing_seconds("picks", "medium")
    assert writing_seconds("picks", "high") > medium
    assert writing_seconds("picks", "low") < medium
    assert writing_seconds("picks", "medium", whole_screener=True) > medium
    assert writing_seconds("report", "medium") < medium


def test_recent_runs_correct_the_estimate() -> None:
    async def run() -> tuple[int, int]:
        before = await corrected_seconds("picks_gather", 100)
        for seconds in (180, 200, 220):
            await record_timing("picks_gather", 100, seconds)
        timings.clear_timing_memory()
        return before, await corrected_seconds("picks_gather", 100)

    assert asyncio.run(run()) == (100, 200)


def test_variants_are_kept_apart() -> None:
    async def run() -> tuple[float, float]:
        for _ in range(3):
            await record_timing("report_writing", 60, 120, "opus:medium")
        timings.clear_timing_memory()
        return (
            await timing_factor("report_writing", "opus:medium"),
            await timing_factor("report_writing", "sonnet:medium"),
        )

    assert asyncio.run(run()) == (2.0, 1.0)


def test_a_failed_stage_is_not_recorded() -> None:
    async def run() -> float:
        with pytest.raises(RuntimeError):
            async with timed("web_search", 60):
                raise RuntimeError("search failed")
        for _ in range(3):
            async with timed("web_search", 1000):
                pass
        timings.clear_timing_memory()
        return await timing_factor("web_search")

    # Only the three quick runs count, which pull the factor to its floor.
    assert asyncio.run(run()) == FACTOR_RANGE[0]


def test_streamed_writing_is_timed_to_the_written_report(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[str, float]] = []

    async def fake_record(stage: str, estimated: float, seconds: float, variant: str = "") -> None:
        recorded.append((stage, estimated))

    monkeypatch.setattr(timings, "record_timing", fake_record)

    async def items() -> AsyncIterator[str]:
        yield "thinking"
        yield "done"

    async def run() -> list[str]:
        return [
            item
            async for item in timed_writing(items(), "review", True, lambda item: item == "done")
        ]

    assert asyncio.run(run()) == ["thinking", "done"]
    assert recorded == [(writing_stage("review", True), writing_estimate("review", True))]


def test_claude_seconds_follow_recent_writing() -> None:
    async def run() -> tuple[tuple[int, int], tuple[int, int]]:
        before = await claude_seconds("report")
        for _ in range(3):
            await record_timing(
                writing_stage("report"),
                writing_estimate("report"),
                writing_estimate("report") * 3,
                timings.main_variant(),
            )
        timings.clear_timing_memory()
        return before, await claude_seconds("report")

    before, after = asyncio.run(run())
    assert after[0] == 3 * before[0]
    assert after[1] == before[1]
