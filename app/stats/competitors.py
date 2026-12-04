"""Each stock's closest competitors, from the stored screener alone: the companies of its
industry nearest it in size, as the Stock page's peer table takes them when no provider
lists any. Claude's Picks and portfolio reviews name them beside the stocks they weigh,
and give the figures of those not already shown, so a stock is judged against its rivals
and not only against its sector's medians."""

from collections.abc import Collection, Mapping, Sequence
from typing import TypeVar

from app.models.screener import ScreenedStock
from app.models.security_facts import COMPETITORS, ScreenerFacts
from app.stats.peers import choose_peers

Row = TypeVar("Row", bound=ScreenerFacts)


def with_competitors(
    rows: Sequence[Row],
    companies: Sequence[ScreenedStock],
    symbols: Collection[str],
    shown: Collection[str] = (),
    limit: int = COMPETITORS,
    listed: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[Row], list[ScreenedStock]]:
    """``rows`` with the ``limit`` closest competitors of each stock among ``symbols``
    named, and those competitors that are neither in ``rows`` nor in ``shown`` (another
    table), once each in the order first named, for a table of their own.

    A competitor is a company of the same industry in ``companies``, nearest in size,
    never another share class of the same company; a stock with no industry, or an ETF,
    has none. Where ``listed`` holds Finnhub's list of a stock's competitors, those it
    lists come first, nearest in size, as on the Stock page's peer table."""
    found = {stock.symbol: stock for stock in companies}
    by_industry: dict[str, list[ScreenedStock]] = {}
    for company in companies:
        if company.industry and company.asset_type == "stock":
            by_industry.setdefault(company.industry, []).append(company)
    present = {row.symbol for row in rows} | set(shown)
    named: dict[str, ScreenedStock] = {}
    out: list[Row] = []
    for row in rows:
        stock = found.get(row.symbol)
        if row.symbol not in symbols or stock is None or not stock.industry:
            out.append(row)
            continue
        industry = [
            other
            for other in by_industry.get(stock.industry, [])
            if other.symbol != stock.symbol and (stock.cik is None or other.cik != stock.cik)
        ]
        peers = choose_peers(
            stock.symbol,
            stock.market_cap,
            industry,
            (listed or {}).get(stock.symbol, []),
            [],
            found,
            stock.cik,
            limit,
        )
        names = [peer.symbol for peer in peers]
        out.append(row.model_copy(update={"competitors": names}))
        for name in names:
            if name not in present and name in found:
                named.setdefault(name, found[name])
    return out, list(named.values())
