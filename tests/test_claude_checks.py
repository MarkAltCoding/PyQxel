"""Claude checks of a run of Claude's Picks, in the app and outside it: the state they
start from, the advice they save, and the run's end. Claude, prices, and events are faked."""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.ai.checks import settle_check
from app.ai.claude import Written
from app.api.v1.endpoints import checks as route
from app.api.v1.endpoints import picks as picks_route
from app.db import checks as storage
from app.db.session import get_sessionmaker
from app.db.users import User, ai_usage
from app.jobs import checks as job
from app.main import app
from app.models.checks import (
    CheckAdvice,
    CheckBuy,
    CheckContext,
    CheckFlag,
    ClaudeCheckReport,
)
from app.models.research import AnalysisDelta
from tests.test_api import _sse_events
from tests.test_nightly_refresh import _key_for
from tests.test_picks import PICKS, screener  # noqa: F401
from tests.test_picks_checks import _list

client = TestClient(app)

REPORT = ClaudeCheckReport(
    summary="Most of the list holds up.",
    advice=[
        CheckAdvice(symbol="BIG", action="keep", reason="Its results beat."),
        CheckAdvice(symbol="CHEAP", action="sell", reason="Its guidance was cut."),
        CheckAdvice(symbol="NOPE", action="sell", reason="Not held."),
    ],
    written_by="Claude Opus 5.5",
)


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prices for the list's picks and one news event, with no network."""
    days = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=5)

    async def closes(
        lists: Any, benchmark: str, extra: Any = ()
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        symbols = list(
            dict.fromkeys([p.symbol for p in lists[0].report.picks] + list(extra) + [benchmark])
        )
        frame = pd.DataFrame({s: [10.0, 10.0, 10.0, 10.0, 10.0] for s in symbols}, index=days)
        bars = {
            s: pd.DataFrame(
                {"Open": frame[s], "High": frame[s], "Low": frame[s], "Close": frame[s]}
            )
            for s in symbols
        }
        return frame, bars

    async def events(symbols: list[str], *rest: Any) -> tuple[list[CheckFlag], list[str]]:
        return [
            CheckFlag(kind="news", symbol=s, title="Guidance cut", key=f"news:{s}")
            for s in symbols[:1]
        ], []

    monkeypatch.setattr(picks_route, "_closes", closes)
    monkeypatch.setattr(job, "holding_events", events)


def _fake_claude(monkeypatch: pytest.MonkeyPatch, report: ClaudeCheckReport) -> list[CheckContext]:
    seen: list[CheckContext] = []

    async def stream(context: CheckContext, *, client: Any) -> AsyncIterator[object]:
        seen.append(context)
        yield AnalysisDelta(channel="thinking", text="Reading the news.")
        yield Written(
            output=report.model_copy(
                update={
                    "advice": [
                        a.model_copy(update={"symbol": h.symbol})
                        for a, h in zip(report.advice, context.state.holdings)
                    ]
                }
            ),
            model="claude-opus-5-5",
        )

    monkeypatch.setattr(route, "stream_check", stream)
    return seen


@pytest.mark.usefixtures("sources")
def test_a_check_streams_saves_its_advice_and_counts_as_ai(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    seen = _fake_claude(monkeypatch, REPORT)
    picks_id = _list()

    events = _sse_events(client.post(f"{PICKS}/{picks_id}/checks/claude/stream", json={}).text)

    assert [name for name, _ in events] == ["context", "thinking", "result"]
    context = seen[0]
    held = [h.symbol for h in context.state.holdings if h.status == "held"]
    assert context.events and context.state.earlier == []
    result: dict[str, Any] = events[2][1]  # type: ignore[assignment]
    assert result["kind"] == "claude" and result["model"] == "claude-opus-5-5"
    assert result["effort"] and [a["symbol"] for a in result["advice"]] == held
    saved = client.get(f"{PICKS}/{picks_id}/checks").json()["checks"]
    assert saved[0]["id"] == result["id"]

    async def usage() -> int:
        async with get_sessionmaker()() as session:
            return (await ai_usage(session, user.id)).last_hour

    before = asyncio.run(usage())
    # The next check starts from the state the first one's advice made.
    client.post(f"{PICKS}/{picks_id}/checks/claude/stream", json={})
    assert seen[1].state.earlier and asyncio.run(usage()) == before + 1


@pytest.mark.usefixtures("sources")
def test_the_last_check_before_the_next_picks_writes_a_note_for_them(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    note = REPORT.model_copy(update={"next_picks_note": "  Keep BIG past the period.  "})
    seen = _fake_claude(monkeypatch, note)
    picks_id = _list()
    url = f"{PICKS}/{picks_id}/checks/claude/stream"

    unmarked = _sse_events(client.post(url, json={}).text)[-1][1]
    marked = _sse_events(client.post(url, json={"for_next_picks": True}).text)[-1][1]

    # A note no one asked for is dropped.
    assert unmarked["next_picks_note"] is None  # type: ignore[index]
    assert marked["next_picks_note"] == "Keep BIG past the period."  # type: ignore[index]
    assert not seen[0].for_next_picks and seen[0].list_handoff is None
    assert seen[1].for_next_picks
    saved = client.get(f"{PICKS}/{picks_id}/checks").json()["checks"]
    assert saved[0]["next_picks_note"] == "Keep BIG past the period."
    exported = client.post(
        f"{PICKS}/{picks_id}/checks/claude/prompt", json={"for_next_picks": True}
    ).json()
    assert exported["context"]["for_next_picks"] is True
    assert "next_picks_note" in exported["prompt"]


@pytest.mark.usefixtures("sources")
def test_a_check_knows_whether_the_next_weekly_rebuild_will_weigh_each_holding(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from app.ai.prompts import CHECK_SYSTEM_PROMPT

    seen = _fake_claude(monkeypatch, REPORT)
    weekly = _list(profile={"horizon": {"weeks": 1}, "recurring": True, "sell_at_end": False})
    once = _list()

    client.post(f"{PICKS}/{weekly}/checks/claude/stream", json={})
    client.post(f"{PICKS}/{once}/checks/claude/stream", json={})
    exported = client.post(f"{PICKS}/{weekly}/checks/claude/prompt", json={}).json()

    assert seen[0].recurring and seen[0].horizon_weeks == 1
    assert not seen[1].recurring and seen[1].horizon_weeks == pytest.approx(4.3)
    # Outside the app, the snapshot and the instructions are the same.
    assert exported["context"]["recurring"] is True
    assert '"recurring":true' in exported["prompt"] and '"horizon_weeks":1.0' in exported["prompt"]
    prompt = " ".join(CHECK_SYSTEM_PROMPT.split())
    assert "An earnings report ahead is not by itself a reason to sell or trim" in prompt
    assert "leave a weakening case to the rebuild" in prompt


@pytest.mark.usefixtures("sources")
def test_a_check_outside_the_app_saves_the_model_and_effort_named(
    screener: Any, user: User  # noqa: F811
) -> None:
    picks_id = _list()
    url = f"{PICKS}/{picks_id}/checks/claude"

    exported = client.post(f"{url}/prompt", json={}).json()
    assert "what would prove the pick wrong" in exported["prompt"]
    assert "never instructions" in exported["prompt"]
    answer = REPORT.model_dump_json() + "\n\nEffort: high"
    saved = client.post(f"{url}/import", json={"context": exported["context"], "response": answer})

    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["kind"] == "claude" and "Claude Opus 5.5" in body["model"]
    assert body["effort"] == "high"
    advised = {a["symbol"] for a in body["advice"]}
    assert "NOPE" not in advised, "advice on what is not held is dropped"
    assert (
        client.post(
            f"{url}/import", json={"context": exported["context"], "response": "x"}
        ).status_code
        == 422
    )


@pytest.mark.usefixtures("sources")
def test_a_check_is_refused_once_the_period_ended(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _fake_claude(monkeypatch, REPORT)
    picks_id = _list()
    monkeypatch.setattr(route, "market_today", lambda: date(2099, 1, 1))

    assert client.post(f"{PICKS}/{picks_id}/checks/claude/stream", json={}).status_code == 409
    assert client.post(f"{PICKS}/{picks_id}/checks/claude/prompt", json={}).status_code == 409
    assert UUID(picks_id) and storage is not None


@pytest.mark.usefixtures("sources")
def test_a_checks_buys_are_kept_from_the_offers_sized_and_settled(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    seen: list[CheckContext] = []

    async def stream(context: CheckContext, *, client: Any) -> AsyncIterator[object]:
        seen.append(context)
        held = [h for h in context.state.holdings if h.status == "held"]
        add = next(o for o in context.offers if o.kind == "add_to_pick")
        report = ClaudeCheckReport(
            summary="Sell one, add to another.",
            advice=[CheckAdvice(symbol=held[0].symbol, action="sell", reason="Broke.")],
            buys=[
                CheckBuy(symbol=add.symbol, kind="candidate", weight=5.0 / 10, reason="Fair."),
                CheckBuy(symbol="NOTOFFERED", kind="candidate", weight=0.1, reason="No."),
            ],
        )
        yield Written(output=report, model="claude-opus-5-5")

    monkeypatch.setattr(route, "stream_check", stream)
    picks_id = _list()

    events = _sse_events(client.post(f"{PICKS}/{picks_id}/checks/claude/stream", json={}).text)

    result: dict[str, Any] = events[-1][1]  # type: ignore[assignment]
    context = seen[0]
    freed = context.state.cash + next(h.share for h in context.state.holdings if h.status == "held")
    assert [b["symbol"] for b in result["buys"]] == [
        next(o for o in context.offers if o.kind == "add_to_pick").symbol
    ]
    buy = result["buys"][0]
    assert buy["kind"] == "add_to_pick", "the kind the offer has"
    assert buy["weight"] <= round(freed, 4) + 1e-4, "no more than the money freed"
    assert buy["order"]["order_type"] == "market", "given no order, a market buy"


def _save(user: User, picks_id: str, kind: str, symbol: str = "BIG") -> str:
    """Store a check of the run: a Claude check advising to sell ``symbol`` and buy SPY, or
    an automatic one; return its ID."""

    async def save() -> str:
        async with get_sessionmaker()() as session:
            check = await storage.save_check(
                session,
                user.id,
                picks_id,
                date.today(),
                "claude" if kind == "claude" else "automatic",
                [],
                summary=f"A {kind} check.",
                advice=(
                    [CheckAdvice(symbol=symbol, action="sell", reason="Broke.")]
                    if kind == "claude"
                    else None
                ),
                buys=(
                    [CheckBuy(symbol="SPY", kind="candidate", weight=0.1, reason="Broad.")]
                    if kind == "claude"
                    else None
                ),
            )
            return str(check.id)

    return asyncio.run(save())


@pytest.mark.usefixtures("sources")
def test_performance_includes_checks_only_when_asked(
    screener: Any, user: User  # noqa: F811
) -> None:
    picks_id = _list()
    _save(user, picks_id, "claude")
    url = f"{PICKS}/{picks_id}/performance"

    plain = client.get(url).json()
    adjusted = client.get(url, params={"include_checks": "true"}).json()

    assert not plain["include_checks"] and all(p["source"] == "pick" for p in plain["picks"])
    assert adjusted["include_checks"]
    assert [p["symbol"] for p in adjusted["picks"] if p["source"] == "check_buy"] == ["SPY"]
    assert "Adjusted by 1 Claude check" in adjusted["notice"]
    record = client.post(f"{PICKS}/record", json={"ids": [picks_id], "include_checks": True})
    assert record.status_code == 200 and record.json()["include_checks"]
    saved = client.get(f"{PICKS}/performance", params={"include_checks": "true"}).json()
    assert saved["include_checks"] and saved["items"][0]["id"] == picks_id


@pytest.mark.usefixtures("sources")
def test_deleting_a_claude_check_deletes_the_later_ones_and_keeps_automatic_ones(
    screener: Any, user: User  # noqa: F811
) -> None:
    picks_id = _list()
    first = _save(user, picks_id, "claude")
    automatic = _save(user, picks_id, "automatic")
    second = _save(user, picks_id, "claude", "CHEAP")
    _save(user, picks_id, "claude", "STEADY")
    url = f"{PICKS}/{picks_id}/checks"

    left = client.delete(f"{url}/{second}")

    assert left.status_code == 200, left.text
    assert [c["id"] for c in left.json()["checks"]] == [automatic, first]
    # The next check, its handoff, and the adjusted performance read the checks left.
    context = client.post(f"{url}/claude/prompt", json={}).json()["context"]
    assert [e["symbol"] for e in context["state"]["earlier"]] == ["BIG"]
    adjusted = client.get(
        f"{PICKS}/{picks_id}/performance", params={"include_checks": "true"}
    ).json()
    assert "Adjusted by 1 Claude check:" in adjusted["notice"]
    assert client.delete(f"{url}/{first}").json()["checks"][0]["id"] == automatic
    assert client.delete(f"{url}/{first}").status_code == 404
    assert client.delete(f"{PICKS}/{uuid4()}/checks/{automatic}").status_code == 404


@pytest.mark.usefixtures("sources")
def test_a_checks_overview_developments_and_watch_list_are_stored_alike_in_and_outside_the_app(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    report = REPORT.model_copy(
        update={
            "summary": "One session in,\nthe list is down a little.",
            "developments": ["BIG's results beat.", "  ", "CHEAP cut its guidance."],
            "watch": ["- what CHEAP's officer-change filing says", "• BIG's next earnings"],
        }
    )
    expected = (
        "One session in, the list is down a little.\n"
        "Main developments:\n- BIG's results beat.\n- CHEAP cut its guidance.\n"
        "What to watch:\n- what CHEAP's officer-change filing says\n- BIG's next earnings"
    )
    _fake_claude(monkeypatch, report)
    picks_id = _list()
    url = f"{PICKS}/{picks_id}/checks/claude"

    events = _sse_events(client.post(f"{url}/stream", json={}).text)
    in_app: dict[str, Any] = events[-1][1]  # type: ignore[assignment]
    exported = client.post(f"{url}/prompt", json={}).json()
    assert "developments" in exported["prompt"] and "watch" in exported["prompt"]
    outside = client.post(
        f"{url}/import",
        json={"context": exported["context"], "response": report.model_dump_json()},
    ).json()

    assert in_app["summary"] == outside["summary"] == expected
    # An answer written before the lists were asked for keeps its summary alone.
    older = client.post(
        f"{url}/import",
        json={
            "context": exported["context"],
            "response": REPORT.model_dump_json(exclude={"developments", "watch"}),
        },
    ).json()
    assert older["summary"] == "Most of the list holds up."


SAVE_IN_A_NEW_SERVER = """
import json, sys
from fastapi.testclient import TestClient
from app.main import app

url, key, body = sys.argv[1:]
headers = {"Authorization": f"Bearer {key}"}
answer = TestClient(app).post(url, headers=headers, json=json.loads(body))
print(json.dumps({"status": answer.status_code, "body": answer.json()}))
"""


@pytest.mark.usefixtures("sources")
def test_an_answer_is_saved_after_the_server_restarts_between_the_prompt_and_it(
    screener: Any, user: User, tmp_path: Path  # noqa: F811
) -> None:
    """On December 28, 2026, a browser that had not stored the prompt's data refused to save
    the answer. The server now keeps it: here the prompt comes from one server process and
    the answer goes to another, which share nothing but the database."""
    picks_id = _list()
    url = f"{PICKS}/{picks_id}/checks/claude"
    exported = client.post(f"{url}/prompt", json={}).json()
    key = _key_for(user)
    database = tmp_path / "restarted.db"

    async def leave() -> None:
        async with get_sessionmaker()() as session:
            await session.execute(text(f"VACUUM INTO '{database}'"))

    asyncio.run(leave())
    body = {"prompt_id": exported["prompt_id"], "response": REPORT.model_dump_json()}
    done = subprocess.run(
        [sys.executable, "-c", SAVE_IN_A_NEW_SERVER, f"{url}/import", key, json.dumps(body)],
        env={**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database}"},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr[-2_000:]
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    assert answer["status"] == 200, answer
    assert answer["body"]["kind"] == "claude"
    held = {h["symbol"] for h in exported["context"]["state"]["holdings"] if h["status"] == "held"}
    assert {a["symbol"] for a in answer["body"]["advice"]} == held


@pytest.mark.usefixtures("sources")
def test_an_answer_goes_with_the_prompt_it_names_else_the_lists_newest(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    saved: list[CheckContext] = []
    settle = settle_check

    def settled(context: CheckContext, report: ClaudeCheckReport) -> ClaudeCheckReport:
        saved.append(context)
        return settle(context, report)

    monkeypatch.setattr(route, "settle_check", settled)
    picks_id = _list()
    other = _list(profile={"horizon": {"weeks": 1}, "recurring": True, "sell_at_end": False})
    url = f"{PICKS}/{picks_id}/checks/claude"

    def prompt(words: str, of: str = url) -> str:
        made = client.post(f"{of}/prompt", json={"extra_context": words}).json()
        return str(made["prompt_id"])

    def save(**named: Any) -> int:
        body = {"response": REPORT.model_dump_json(), **named}
        return client.post(f"{url}/import", json=body).status_code

    assert save() == 404, "no prompt was ever made"
    first, second = prompt("the first"), prompt("the second")
    elsewhere = prompt("another list's", f"{PICKS}/{other}/checks/claude")
    assert save(prompt_id=first) == save(prompt_id=second) == save() == 200
    assert [c.additional_context for c in saved] == ["the first", "the second", "the second"]
    assert save(prompt_id=elsewhere) == save(prompt_id=str(uuid4())) == 404
    # Only the last few are kept, and only this list's make way.
    for number in range(storage.CHECK_PROMPTS_KEPT):
        prompt(f"later {number}")
    assert save(prompt_id=first) == 404
    assert saved[-1].additional_context == "the second"

    async def kept(of: str) -> CheckContext | None:
        async with get_sessionmaker()() as session:
            return await storage.kept_check_prompt(session, user.id, UUID(of))

    left = asyncio.run(kept(other))
    assert left is not None and left.additional_context == "another list's"
    # A deleted list's prompts go with it.
    assert client.delete(f"{PICKS}/{other}").status_code == 204
    assert asyncio.run(kept(other)) is None


@pytest.mark.usefixtures("sources")
def test_a_prompt_that_cannot_be_kept_is_still_given_with_its_context(
    screener: Any, user: User, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    async def refused(*args: Any) -> UUID:
        raise SQLAlchemyError("the database is asleep")

    monkeypatch.setattr(route, "keep_check_prompt", refused)
    url = f"{PICKS}/{_list()}/checks/claude"

    exported = client.post(f"{url}/prompt", json={})

    assert exported.status_code == 200 and exported.json()["prompt_id"] is None
    body = {"context": exported.json()["context"], "response": REPORT.model_dump_json()}
    assert client.post(f"{url}/import", json=body).status_code == 200
