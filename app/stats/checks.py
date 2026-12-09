"""What an automatic check flags on a run of Claude's Picks, from data already fetched: an
exit (stop-loss or profit target) the day's prices reached, and events for a holding
(earnings coming, a new SEC filing, company news). No network calls and no advice: an
event is flagged for the person to look at, never as a reason to sell.
"""

import hashlib
from datetime import date, datetime, timedelta

from app.core.clock import market_day
from app.core.text import listed
from app.models.alternative import SecFiling
from app.models.checks import CheckFlag
from app.models.news import NewsArticle
from app.models.picks import PickPerformance
from app.models.signals import EarningsDate
from app.stats.schedule import is_trading_day, session_ready

EARNINGS_AHEAD_DAYS: int = 7
"""How far ahead a coming earnings report is flagged: a week, so it is seen in time."""

NEWS_EACH: int = 2
"""Most headlines flagged for one holding in an evening, the most important first."""

FILING_FORMS: frozenset[str] = frozenset(
    {"8-K", "10-Q", "10-K", "6-K", "20-F", "40-F", "SC 13D", "SC 13G", "S-1", "S-3", "DEF 14A"}
)
"""The SEC forms worth a flag (and their amendments, ``/A``): results, material events,
large stakes, and new shares. Insiders' Form 4s are left out, as too many to flag."""

EVENT_ADVICE: str = (
    "Events are flagged for you to weigh, not as a reason to sell: run a Claude check to "
    "read them against each pick’s reasons."
)
"""What every evening with an event flagged adds, in the app and the email."""

HOURS: dict[str, str] = {
    "bmo": "before the open",
    "amc": "after the close",
    "dmh": "during the day",
}


def check_day(now: datetime) -> date:
    """The latest trading day whose closing prices are ready by ``now``
    (:func:`~app.stats.schedule.session_ready`), which an evening's check reads."""
    day = market_day(now)
    while not (is_trading_day(day) and session_ready(day) <= now):
        day -= timedelta(days=1)
    return day


def _day(day: date) -> str:
    return f"{day:%a}, {day:%b} {day.day}"


def exit_flags(
    performances: list[PickPerformance], after: date | None, through: date
) -> list[CheckFlag]:
    """A flag for each pick whose stop-loss or profit target the prices reached after
    ``after`` (any time, when ``None``) through ``through``: the plan's own exit, so the
    flag says what happened, not what to do."""
    flags: list[CheckFlag] = []
    for pick in performances:
        sold, by = pick.sold_on, pick.sold_by
        if sold is None or by is None or sold > through or (after is not None and sold <= after):
            continue
        what = "stop-loss" if by == "stop_loss" else "profit target"
        flags.append(
            CheckFlag(
                kind=by,
                symbol=pick.symbol,
                title=f"Reached its {what} on {_day(sold)}",
                detail=pick.note,
                day=sold,
                key=f"{by}:{pick.symbol}:{sold.isoformat()}",
            )
        )
    return flags


def earnings_flag(
    symbol: str, earnings: EarningsDate | None, today: date, last_day: date
) -> CheckFlag | None:
    """A flag when ``symbol`` reports earnings within :data:`EARNINGS_AHEAD_DAYS` of
    ``today`` and by the run's ``last_day``; ``None`` otherwise."""
    if earnings is None:
        return None
    day = earnings.date
    if day < today or day > min(today + timedelta(days=EARNINGS_AHEAD_DAYS), last_day):
        return None
    hour = HOURS.get(earnings.hour or "")
    return CheckFlag(
        kind="earnings",
        symbol=symbol,
        title=f"Reports earnings {_day(day)}{f', {hour}' if hour else ''}",
        detail="Prices often move most on the day after a report.",
        day=day,
        key=f"earnings:{symbol}:{day.isoformat()}",
    )


def _material(form: str) -> bool:
    return form.upper().removesuffix("/A").strip() in FILING_FORMS


def filing_flags(symbol: str, filings: list[SecFiling], since: date) -> list[CheckFlag]:
    """A flag for each material filing (:data:`FILING_FORMS`) ``symbol``'s company made on
    or after ``since``."""
    flags: list[CheckFlag] = []
    for filing in filings:
        if filing.filed < since or not _material(filing.form):
            continue
        flags.append(
            CheckFlag(
                kind="filing",
                symbol=symbol,
                title=f"Filed a {filing.form} with the SEC on {_day(filing.filed)}",
                detail=listed(filing.items) or None,
                day=filing.filed,
                url=filing.url,
                key=f"filing:{symbol}:{filing.url or f'{filing.form}:{filing.filed}'}",
            )
        )
    return flags


def news_flags(symbol: str, articles: list[NewsArticle], since: datetime) -> list[CheckFlag]:
    """Flags for up to :data:`NEWS_EACH` of ``symbol``'s articles published after
    ``since``, the most important first, leaving out those not about the company."""
    fresh = [
        article
        for article in articles
        if article.published_at > since and article.about_company is not False
    ]
    fresh.sort(key=lambda a: (a.importance or 0.0, a.published_at), reverse=True)
    flags: list[CheckFlag] = []
    for article in fresh[:NEWS_EACH]:
        token = hashlib.sha256((article.url or article.headline).encode()).hexdigest()[:16]
        flags.append(
            CheckFlag(
                kind="news",
                symbol=symbol,
                title=article.headline,
                detail=article.source,
                day=article.published_at.date(),
                url=article.url or None,
                key=f"news:{symbol}:{token}",
            )
        )
    return flags


def summary(flags: list[CheckFlag]) -> str:
    """The flags in a line: what reached an exit, and how many events for which holdings."""
    exits = [
        f"{flag.symbol} {flag.title[0].lower()}{flag.title[1:]}"
        for flag in flags
        if flag.kind in ("stop_loss", "take_profit")
    ]
    events = [flag for flag in flags if flag.kind not in ("stop_loss", "take_profit")]
    parts = list(exits)
    if events:
        symbols = listed(list(dict.fromkeys(flag.symbol for flag in events)))
        count = len(events)
        parts.append(f"{count} {'event' if count == 1 else 'events'} for {symbols}")
    text = "; ".join(parts) + "."
    return text[0].upper() + text[1:]
