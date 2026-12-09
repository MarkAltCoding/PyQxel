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


def checks_text(checks: Sequence[PicksCheck]) -> str | None:
    """Every flag and piece of advice of a list's ``checks``, oldest first, a line each, as
    ``web/src/lib/handoff.ts: checksText`` writes them; ``None`` when there are none."""
    lines: list[str] = []
    for check in sorted(checks, key=lambda item: item.created_at):
        label = (
            f"{_day(check.market_day)}, {'Claude' if check.kind == 'claude' else 'automatic'} check"
        )
        for flag in check.flags:
            lines.append(f"- {label}: {flag.symbol}: {flag.title}")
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
            lines.append(f"- {label}: {advice.symbol}: {what}. {advice.reason.strip()}")
        for buy in check.buys:
            lines.append(
                f"- {label}: {'add to' if buy.kind == 'add_to_pick' else 'buy'} {buy.symbol}, "
                f"{_percent(buy.weight)}% of the money. "
                f"{buy.reason.strip()}"
            )
    return f"{CHECKS_HEADING}\n" + "\n".join(lines) if lines else None


def handoff_with_orders(
    note: str | None, orders: str | None, checks: str | None = None
) -> str | None:
    """A list's handoff ``note`` with ``orders``, how its limit buys went, and ``checks``
    (:func:`checks_text`) after it; whichever are present, or ``None`` when none are."""
    parts = [
        (note or "").strip(),
        f"{ORDERS_HEADING}\n{orders.strip()}" if orders and orders.strip() else "",
        (checks or "").strip(),
    ]
    text = "\n\n".join(part for part in parts if part)
    return text or None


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
