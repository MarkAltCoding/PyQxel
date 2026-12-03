"""The first pass over the whole screener: which securities it reads, the parts it reads
them in, how many each part names, and how the parts' answers become one shortlist.

The parts follow the sectors, so each part compares a company with its rivals, and are
at most :data:`PART_SECURITIES` long, so each fits one request with room to spare (and
one chat on claude.ai, for the prompts taken outside the app). Each part names a share
of the shortlist in proportion to its size, and the shortlist takes each part's most
promising in turn, so the main pass sees the best of every sector first.
"""

import math
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from app.models.first_pass import FirstPassAnswer, FirstPassPick
from app.models.screener import ScreenedStock
from app.stats.picks import MIN_DOLLAR_VOLUME, MIN_MARKET_CAP, MIN_PRICE
from app.stats.share_classes import main_classes

PART_SECURITIES: int = 2_000
"""Most securities one part reads: about 150,000 tokens of figures."""

ETF_GROUP: str = "ETFs"
"""The group ETFs are read in, since they have no sector."""


def eligible(
    stocks: Iterable[ScreenedStock], kinds: Collection[str] = (), kept: Collection[str] = ()
) -> list[ScreenedStock]:
    """The securities among ``stocks`` that could be picked: of ``kinds`` (any, when
    empty), trading at least $5 million a day, priced at $2 or more, and for a stock, worth
    $300 million or more, as the screener's leaders must be; each company once, in the
    share class that stands for it (one in ``kept``, those held or added, stays)."""
    found = [
        stock
        for stock in stocks
        if (not kinds or stock.asset_type in kinds)
        and (stock.avg_dollar_volume or 0.0) >= MIN_DOLLAR_VOLUME
        and (stock.price or 0.0) >= MIN_PRICE
        and (stock.asset_type != "stock" or (stock.market_cap or 0.0) >= MIN_MARKET_CAP)
    ]
    main = main_classes(found, kept)
    return [stock for stock in found if main.get(stock.symbol, stock.symbol) == stock.symbol]


def _group(stock: ScreenedStock) -> str:
    if stock.asset_type == "etf":
        return ETF_GROUP
    return stock.sector or "Other"


@dataclass(frozen=True)
class Part:
    """One part of the screener the first pass reads."""

    stocks: list[ScreenedStock]
    sectors: list[str]


def split_parts(stocks: Sequence[ScreenedStock], most: int = PART_SECURITIES) -> list[Part]:
    """``stocks`` in parts of at most ``most``, as even as whole sectors allow: each
    sector, largest companies first, stays in one part where it fits, and a sector larger
    than a part is cut by size."""
    if not stocks:
        return []
    count = math.ceil(len(stocks) / most)
    target = math.ceil(len(stocks) / count)
    groups: dict[str, list[ScreenedStock]] = {}
    for stock in stocks:
        groups.setdefault(_group(stock), []).append(stock)
    pieces: list[tuple[str, list[ScreenedStock]]] = []
    for name in sorted(groups, key=lambda name: (name == ETF_GROUP, name)):
        ordered = sorted(
            groups[name], key=lambda s: (s.market_cap_rank or math.inf, -(s.avg_dollar_volume or 0))
        )
        for start in range(0, len(ordered), most):
            pieces.append((name, ordered[start : start + most]))
    parts: list[Part] = []
    current: list[ScreenedStock] = []
    names: list[str] = []
    for name, piece in pieces:
        if current and (len(current) + len(piece) > most or len(current) >= target):
            parts.append(Part(current, names))
            current, names = [], []
        current = current + piece
        if name not in names:
            names.append(name)
    if current:
        parts.append(Part(current, names))
    return parts


def quotas(sizes: Sequence[int], shortlist: int) -> list[int]:
    """How many securities each part of ``sizes`` names, in proportion to its size, at
    least one each and never more than it holds, ``shortlist`` in all as far as the parts
    allow (largest remainders first)."""
    total = sum(sizes)
    if total == 0:
        return [0 for _ in sizes]
    wanted = min(shortlist, total)
    shares = [wanted * size / total for size in sizes]
    counts = [min(size, max(1, math.floor(share))) for size, share in zip(sizes, shares)]
    by_remainder = sorted(
        range(len(sizes)), key=lambda i: (-(shares[i] - math.floor(shares[i])), i)
    )
    while sum(counts) < wanted:
        grew = False
        for i in by_remainder:
            if sum(counts) >= wanted:
                break
            if counts[i] < sizes[i]:
                counts[i] += 1
                grew = True
        if not grew:
            break
    return counts


@dataclass(frozen=True)
class Shortlist:
    """The parts' answers, as one shortlist."""

    picks: list[FirstPassPick]
    dropped: list[str]
    """Tickers the answers named that are not among those read, left out."""


def merge_answers(
    answers: Sequence[FirstPassAnswer], parts: Sequence[Part], counts: Sequence[int]
) -> Shortlist:
    """One shortlist from each part's answer: at most its quota from each part, of the
    securities that part read (any other is dropped), each once, the parts taking turns in
    proportion to their quotas, so the most promising of every part come first."""
    ranked: list[tuple[float, int, FirstPassPick]] = []
    dropped: list[str] = []
    taken: set[str] = set()
    for index, (answer, part, quota) in enumerate(zip(answers, parts, counts, strict=True)):
        read = {stock.symbol for stock in part.stocks}
        kept = 0
        for pick in answer.shortlist:
            symbol = pick.symbol.replace(".", "-")
            if symbol not in read:
                if symbol not in taken:
                    dropped.append(pick.symbol)
                continue
            if symbol in taken or kept >= quota:
                continue
            taken.add(symbol)
            ranked.append(
                ((kept + 0.5) / max(quota, 1), index, pick.model_copy(update={"symbol": symbol}))
            )
            kept += 1
    ranked.sort(key=lambda item: (item[0], item[1]))
    return Shortlist([pick for _, _, pick in ranked], list(dict.fromkeys(dropped)))
