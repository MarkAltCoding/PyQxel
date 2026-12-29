"""The handoff a recurring list of Claude's Picks writes for the next list, as the labeled
block the next picks' additional context holds.

The web adds this block when the person clicks "Use in my next picks"
(``web/src/lib/handoff.ts``); scheduled picks add it on the server, from the schedule's
previous list, since no one is there to click. Both write the same block, so either one
finds and replaces the other's: a first line naming the list it came from, the note and
how its limit buys went, and a closing marker.
"""

import math
import re
from collections.abc import Sequence
from datetime import date, datetime

from app.core.clock import MARKET_ZONE
from app.models.checks import PicksCheck
from app.models.picks import PicksScorecard

HANDOFF_END: str = "[End of the handoff from Claude’s Picks]"
"""The closing line of a handoff block."""

ORDERS_HEADING: str = "How its limit buys went, as PyQxel replayed them on daily prices:"
"""The heading of the part of a handoff that says how the list's limit buys went."""

CHECKS_HEADING: str = "What checks on this list found, oldest first:"
"""The heading of the part of a handoff that lists its checks' flags and advice."""

_HANDOFF_START = re.compile(r"^From Claude['’]s Picks of [^\n]*: its handoff for this list$", re.M)


def _percent(share: float) -> int:
    """``share`` as a whole percent, halves rounded up, as JavaScript's ``Math.round``."""
    return math.floor(share * 100 + 0.5)


def _day(day: date) -> str:
    return f"{day:%b} {day.day}, {day.year}"


def _moment(moment: datetime) -> str:
    """``moment`` in New York, as ``Dec 11, 2026, 4:05 PM ET``, as
    ``web/src/lib/handoff.ts: moment`` writes it."""
    local = moment.astimezone(MARKET_ZONE)
    hour = local.hour % 12 or 12
    noon = "AM" if local.hour < 12 else "PM"
    return f"{_day(local.date())}, {hour}:{local.minute:02d} {noon} ET"


def _check_heading(check: PicksCheck) -> str:
    """The line that heads a check's part of the handoff: its kind, when it was made, and
    the trading day whose prices it read, when that is an earlier day."""
    kind = "Claude check" if check.kind == "claude" else "Automatic check"
    heading = f"{kind} made {_moment(check.created_at)}"
    if check.market_day != check.created_at.astimezone(MARKET_ZONE).date():
        heading += f", on prices through {_day(check.market_day)}"
    return f"{heading}:"


SERIOUS_MARK: str = " (a serious filing, of a kind that often comes before large losses)"
"""What follows a serious filing's flag in the handoff, so the next list weighs it as the
app and the email mark it."""


def checks_text(checks: Sequence[PicksCheck]) -> str | None:
    """What a list's ``checks`` found, oldest first, each under a line saying when it was
    made: its summary, flags (a serious filing's marked with :data:`SERIOUS_MARK`), advice,
    buys, and note for the next list, a line each, as ``web/src/lib/handoff.ts: checksText``
    writes them; ``None`` when there are none."""
    parts: list[str] = []
    for check in sorted(checks, key=lambda item: item.created_at):
        lines: list[str] = []
        if check.kind == "claude" and check.summary and check.summary.strip():
            lines.append(f"In short: {check.summary.strip()}")
        for flag in check.flags:
            lines.append(f"- {flag.symbol}: {flag.title}{SERIOUS_MARK if flag.serious else ''}")
        # Without buys, the money a sale or trim frees is held as cash.
        cash = "" if check.buys else ", the money held as cash"
        for advice in check.advice:
            if advice.action == "keep":
                what = "keep"
            elif advice.action == "sell":
                what = f"sell at the next open{cash}"
            else:
                weight = (
                    f" to {_percent(advice.target_weight or 0)}%"
                    if advice.target_weight is not None
                    else ""
                )
                what = f"trim{weight} at the next open{cash}"
            lines.append(f"- {advice.symbol}: {what}. {advice.reason.strip()}")
        for buy in check.buys:
            lines.append(
                f"- {'Add to' if buy.kind == 'add_to_pick' else 'Buy'} {buy.symbol}, "
                f"{_percent(buy.weight)}% of the money. "
                f"{buy.reason.strip()}"
            )
        if check.next_picks_note and check.next_picks_note.strip():
            lines.append(
                "Its note for the next list, as the person’s last check before it:\n"
                + check.next_picks_note.strip()
            )
        if lines:
            parts.append("\n".join([_check_heading(check), *lines]))
    return f"{CHECKS_HEADING}\n\n" + "\n\n".join(parts) if parts else None


SCORECARD_LAST_LINE: str = (
    "Single weeks are noise: change habits on patterns across these weeks, not on one week."
)
"""The scorecard's closing line, against reacting to one week."""


def _tenths(value: float) -> float:
    """``value`` to one decimal, halves rounded up, as JavaScript's ``Math.round``."""
    return math.floor(value * 10 + 0.5) / 10


def _points(share: float, sign: bool = True) -> str:
    """``share`` as percentage points with one decimal, as ``+0.4`` (or ``0.4``)."""
    value = _tenths(share * 100)
    return f"{value:+.1f}" if sign else f"{value:.1f}"


def scorecard_text(card: PicksScorecard | None) -> str | None:
    """PyQxel's scorecard of the routine's recent lists as the handoff's last part, as
    ``web/src/lib/handoff.ts: scorecardText`` writes it; ``None`` with no list counted."""
    if card is None or card.lists == 0:
        return None
    noun = "list" if card.lists == 1 else "lists"
    lines = [
        f"PyQxel’s scorecard of this routine’s last {card.lists} {noun} whose periods are "
        "over, measured by the app:"
    ]
    if card.excess is not None:
        band = (
            f" (noise band ±{_points(card.noise, sign=False)} points)"
            if card.noise is not None
            else ""
        )
        lines.append(
            f"- Against the S&P 500: {_points(card.excess)} points a list on average{band}."
        )
    if card.turnover is not None:
        lines.append(
            f"- Planned turnover: {_points(card.turnover, sign=False)}% of the portfolio a "
            "list on average."
        )
    if card.ranged_picks and card.above_upside is not None and card.below_downside is not None:
        line = (
            f"- Ranges: of {card.ranged_picks} picks bought, {_percent(card.above_upside)}% "
            f"ended above their upside and {_percent(card.below_downside)}% below their "
            "downside (about 10% each fits ranges at the 90th and 10th percentiles)"
        )
        if card.limit_correlation is not None:
            corr = math.floor(card.limit_correlation * 100 + 0.5) / 100
            line += f"; return_at_limit and the realized returns correlated at {corr:.2f}"
        lines.append(line + ".")
    follow = [
        (
            f"the names sold returned {_points(card.sold_return)}%"
            if card.sold_return is not None
            else ""
        ),
        (
            f"the names newly bought {_points(card.bought_return)}%"
            if card.bought_return is not None
            else ""
        ),
    ]
    if card.follow_lists and any(follow):
        lists = "list" if card.follow_lists == 1 else "lists"
        lines.append(
            f"- Over the four weeks after each list ({card.follow_lists} {lists}), "
            + " and ".join(part for part in follow if part)
            + " on average."
        )
    lines.append(SCORECARD_LAST_LINE)
    return "\n".join(lines)


def handoff_with_orders(
    note: str | None,
    orders: str | None,
    checks: str | None = None,
    scorecard: str | None = None,
) -> str | None:
    """A list's handoff ``note`` with ``orders``, how its limit buys went, ``checks``
    (:func:`checks_text`), and ``scorecard`` (:func:`scorecard_text`) after it; whichever
    are present, or ``None`` when none are."""
    parts = [
        (note or "").strip(),
        f"{ORDERS_HEADING}\n{orders.strip()}" if orders and orders.strip() else "",
        (checks or "").strip(),
        (scorecard or "").strip(),
    ]
    text = "\n\n".join(part for part in parts if part)
    return text or None


GAP_START: str = "PyQxel’s note: "
"""How the line on periods with no list begins (:func:`gap_note`)."""


def gap_note(made_at: datetime, horizon_weeks: float, now: datetime) -> str | None:
    """The line that says periods went by with no list handed on, when a list held for
    ``horizon_weeks`` is that much older ``now`` than one period, as
    ``web/src/lib/handoff.ts: gapNote`` writes it; ``None`` when the next list is on time,
    or for a hold under a week, whose next list a weekend alone puts off."""
    if horizon_weeks < 1:
        return None
    days = (now.astimezone(MARKET_ZONE).date() - made_at.astimezone(MARKET_ZONE).date()).days
    missed = math.floor(days / (7 * horizon_weeks) + 0.5) - 1
    if missed < 1:
        return None

    def weeks(count: float) -> tuple[str, bool]:
        whole = math.floor(count + 0.5)
        return ("one", True) if whole == 1 else (str(whole), False)

    held, one = weeks(horizon_weeks)
    more, alone = weeks(missed * horizon_weeks)
    return (
        f"{GAP_START}this list was for {held} {'week' if one else 'weeks'}, and about {more} more "
        f"{'week' if alone else 'weeks'} went by with no list after it. Go by the portfolio for "
        "what is held now, and weigh what changed since."
    )


def handoff_block(text: str, made_at: datetime) -> str:
    """The handoff ``text`` of the list made at ``made_at``, as the block the context holds,
    dated as the web dates it (``Dec 7, 2026``, New York's day)."""
    local = made_at.astimezone(MARKET_ZONE)
    return (
        f"From Claude’s Picks of {local:%b} {local.day}, {local.year}: its handoff for this "
        f"list\n{text.strip()}\n{HANDOFF_END}"
    )


def _find_block(context: str) -> tuple[int, int] | None:
    opened = _HANDOFF_START.search(context)
    if opened is None:
        return None
    closed = context.find(HANDOFF_END, opened.start())
    if closed < 0:
        return None
    return opened.start(), closed + len(HANDOFF_END)


def with_handoff(context: str | None, block: str, most: int | None = None) -> str:
    """``context`` with ``block`` in it: in place of an older handoff block, else after the
    rest, a blank line between. With ``most``, the rest is cut from its start so the whole
    fits, the handoff kept whole."""
    context = context or ""
    found = _find_block(context)
    if found is not None:
        before, after = context[: found[0]], context[found[1] :]
    else:
        before, after = context.rstrip(), ""
        if before:
            before += "\n\n"
    whole = before + block + after
    if most is None or len(whole) <= most:
        return whole
    room = most - len(block) - len(after)
    if room >= 0:
        return before[len(before) - room :] + block + after
    return block[:most]
