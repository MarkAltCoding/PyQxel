"""Which share class stands for a company that lists several.

Some companies list more than one class of common stock, such as Alphabet's GOOGL (Class
A, with votes) and GOOG (Class C, without), or Berkshire Hathaway's BRK-A and BRK-B. The
screener knows them as one company because the SEC files them under one registrant (its
CIK). Wherever the app picks one class to stand for the company (Claude's Picks and their
orders, a review's suggestions, peers, and the screener's first-listed ticker), it takes
the same one: the class with the most average daily dollar volume, the one most people
trade, which has the tightest spreads and is the easiest to buy and sell. A class the
person already holds, or added by hand, stays as it is. The figures come from the
screener's provider data and the SEC's registrant numbers, not a list kept by hand.
"""

from collections.abc import Collection, Iterable, Sequence

from app.models.screener import ScreenedStock


def _volume(stock: ScreenedStock) -> float:
    return stock.avg_dollar_volume or 0.0


def main_classes(stocks: Iterable[ScreenedStock], kept: Collection[str] = ()) -> dict[str, str]:
    """For each stock of a company with several classes among ``stocks``, the class that
    stands for the company: one in ``kept`` (held or added by hand) when there is one, the
    most traded of them, else the most traded of all; ties go to the first by symbol.
    Every class in ``kept`` stands for itself, so holding one class and adding another
    keeps both. A company with one class is left out."""
    by_company: dict[int, list[ScreenedStock]] = {}
    for stock in stocks:
        if stock.cik is not None and stock.asset_type == "stock":
            by_company.setdefault(stock.cik, []).append(stock)
    chosen: dict[str, str] = {}
    for classes in by_company.values():
        if len({stock.symbol for stock in classes}) < 2:
            continue
        pool = [stock for stock in classes if stock.symbol in kept] or classes
        main = min(pool, key=lambda stock: (-_volume(stock), stock.symbol)).symbol
        for stock in classes:
            chosen[stock.symbol] = stock.symbol if stock.symbol in kept else main
    return chosen


def other_classes(stocks: Iterable[ScreenedStock]) -> dict[str, list[str]]:
    """Each stock's other share classes among ``stocks``, most traded first; a stock
    with none is left out."""
    by_company: dict[int, list[ScreenedStock]] = {}
    for stock in stocks:
        if stock.cik is not None and stock.asset_type == "stock":
            by_company.setdefault(stock.cik, []).append(stock)
    others: dict[str, list[str]] = {}
    for classes in by_company.values():
        ordered = sorted(classes, key=lambda stock: (-_volume(stock), stock.symbol))
        for stock in ordered:
            rest = [other.symbol for other in ordered if other.symbol != stock.symbol]
            if rest:
                others[stock.symbol] = rest
    return others


def main_class_first(classes: Sequence[str], volumes: dict[str, float]) -> list[str]:
    """A company's classes in the order the screener lists them together: the most traded
    first, as the one that stands for the company, then the rest as they came."""
    if len(classes) < 2:
        return list(classes)
    main = min(classes, key=lambda symbol: (-volumes.get(symbol, 0.0), symbol))
    return [main, *(symbol for symbol in classes if symbol != main)]
