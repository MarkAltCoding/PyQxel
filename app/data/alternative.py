"""A company's lobbying, government contracts, and patents from Finnhub, on the user's own
key, and its SEC filings from EDGAR, which needs none.

Finnhub's free plan covers the first three for US companies, as checked against a free key
in October 2026: lobbying disclosures filed under the Lobbying Disclosure Act, federal
awards from USAspending.gov, and patents and applications published by the USPTO. The list
of SEC filings comes from the company's EDGAR submissions, public data, so it is shown
even without a Finnhub key and spends none of its requests. They change at most daily,
so answers are reused for a day. Each part is fetched on its own, and one that cannot
be supplied is left out with a notice rather than failing the rest.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

import httpx2

from app.data.fetcher import (
    DataFetchError,
    FinnhubRateLimitError,
    ProviderNotConfiguredError,
    ProviderPlanError,
    finnhub_abroad_hint,
    finnhub_key,
    finnhub_symbol,
)
from app.core.text import listed
from app.data.finnhub import cached_get
from app.data.sec_edgar import share_classes
from app.models.alternative import (
    AlternativeRecords,
    GovernmentAward,
    LobbyingFiling,
    Patent,
    SecFiling,
)

ALTERNATIVE_TTL_SECONDS: float = 24 * 60 * 60
"""How long each answer is reused."""
LOBBYING_YEARS: int = 2
"""Calendar years of lobbying disclosures fetched, this one included; they are filed
quarterly, weeks after the quarter, so this year's total is partial."""
CONTRACT_DAYS: int = 365
"""Days of federal awards fetched."""
PATENT_DAYS: int = 365
"""Days of patent publications fetched."""
FILING_DAYS: int = 90
"""Days of SEC filings fetched."""
PART_NAMES: tuple[str, ...] = ("lobbying", "government contracts", "patents", "SEC filings")
MAX_SHARE_CLASSES: int = 2
"""Other share classes asked, at most, when a company's own ticker has no records."""


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: object) -> str | None:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    return text or None


def _rows(payload: Any, key: str | None = "data") -> list[dict[str, Any]]:
    rows = payload.get(key) if key and isinstance(payload, dict) else payload
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


async def _window(
    path: str, symbol: str, start: date, end: date, client: httpx2.AsyncClient | None
) -> Any:
    params = {"symbol": finnhub_symbol(symbol), "from": start.isoformat(), "to": end.isoformat()}
    return await cached_get(path, params, client, ttl=ALTERNATIVE_TTL_SECONDS)


async def fetch_lobbying(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[LobbyingFiling]:
    """Lobbying disclosures of last year and this one, newest first."""
    start = date(today.year - LOBBYING_YEARS + 1, 1, 1)
    payload = await _window("stock/lobbying", symbol, start, today, client)
    filings: list[LobbyingFiling] = []
    for row in _rows(payload):
        year = row.get("year")
        if not isinstance(year, int) or year < today.year - LOBBYING_YEARS + 1:
            continue
        expenses, income = _number(row.get("expenses")), _number(row.get("income"))
        filings.append(
            LobbyingFiling(
                year=year,
                period=_text(row.get("period")),
                in_house=expenses is not None,
                amount=expenses if expenses is not None else income,
                url=_text(row.get("documentUrl")),
            )
        )
    return sorted(filings, key=lambda f: (f.year, f.period or ""), reverse=True)


async def fetch_contracts(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[GovernmentAward]:
    """Federal awards of the last year, newest first."""
    payload = await _window(
        "stock/usa-spending", symbol, today - timedelta(days=CONTRACT_DAYS), today, client
    )
    awards: list[GovernmentAward] = []
    for row in _rows(payload):
        day, value = _day(row.get("actionDate")), _number(row.get("totalValue"))
        if day is None or value is None:
            continue
        awards.append(
            GovernmentAward(
                action_date=day,
                recipient=_text(row.get("recipientName")) or "Unknown",
                agency=_text(row.get("awardingAgencyName")),
                sub_agency=_text(row.get("awardingSubAgencyName")),
                value=value,
                description=_text(row.get("awardDescription")),
                performance_end=_day(row.get("performanceEndDate")),
                url=_text(row.get("permalink")),
            )
        )
    return sorted(awards, key=lambda award: award.action_date, reverse=True)


async def fetch_patents(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[Patent]:
    """Patents and applications published in the last year, newest first."""
    payload = await _window(
        "stock/uspto-patent", symbol, today - timedelta(days=PATENT_DAYS), today, client
    )
    patents: list[Patent] = []
    for row in _rows(payload):
        description = _text(row.get("description"))
        if description is None:
            continue
        patents.append(
            Patent(
                filing_date=_day(row.get("filingDate")),
                publication_date=_day(row.get("publicationDate")),
                number=_text(row.get("patentNumber")),
                description=description,
                status=_text(row.get("filingStatus")),
                kind=_text(row.get("patentType")),
            )
        )
    return sorted(patents, key=lambda patent: patent.publication_date or date.min, reverse=True)


EDGAR_ARCHIVE_URL: str = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
"""A filing's main document on EDGAR."""

FORM_8K_ITEMS: dict[str, str] = {
    "1.01": "Material agreement entered",
    "1.02": "Material agreement ended",
    "1.03": "Bankruptcy or receivership",
    "1.05": "Cybersecurity incident",
    "2.01": "Acquisition or sale of assets completed",
    "2.02": "Results of operations",
    "2.03": "New debt or obligation",
    "2.04": "Debt accelerated",
    "2.05": "Exit or restructuring costs",
    "2.06": "Impairment",
    "3.01": "Delisting notice or listing transfer",
    "3.02": "Unregistered sale of shares",
    "3.03": "Change to shareholders' rights",
    "4.01": "Auditor changed",
    "4.02": "Earlier financial statements no longer to be relied on",
    "5.01": "Change in control",
    "5.02": "Director or officer departure or appointment",
    "5.03": "Bylaws or fiscal year amended",
    "5.07": "Shareholder vote results",
    "7.01": "Regulation FD disclosure",
    "8.01": "Other events",
}
"""What each numbered item of an 8-K, a company's report of a material event, announces.
Item 9.01, the exhibits, says nothing on its own and is left out."""


def form_8k_items(raw: object) -> list[str]:
    """The items an 8-K lists in EDGAR's comma-separated ``items`` field, in words."""
    if not isinstance(raw, str):
        return []
    return [
        FORM_8K_ITEMS[item] for item in raw.replace(" ", "").split(",") if item in FORM_8K_ITEMS
    ]


def parse_submissions(submissions: Any, cik: int, since: date) -> list[SecFiling]:
    """The filings in a company's EDGAR submissions filed on or after ``since``, newest
    first."""
    recent = (
        (submissions.get("filings") or {}).get("recent") or {}
        if isinstance(submissions, dict)
        else {}
    )
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accessions = recent.get("accessionNumber") or []
    documents = recent.get("primaryDocument") or []
    items = recent.get("items") or []
    items = list(items) + [None] * (len(forms) - len(items))
    filings: list[SecFiling] = []
    for form, filed_text, accession, document, listed_items in zip(
        forms, dates, accessions, documents, items, strict=False
    ):
        filed = _day(filed_text)
        if not form or filed is None or filed < since:
            continue
        filings.append(
            SecFiling(
                form=str(form),
                filed=filed,
                url=(
                    EDGAR_ARCHIVE_URL.format(
                        cik=cik, accession=str(accession).replace("-", ""), document=document
                    )
                    if accession and document
                    else None
                ),
                items=form_8k_items(listed_items) if str(form).startswith("8-K") else [],
            )
        )
    return sorted(filings, key=lambda filing: filing.filed, reverse=True)


class NotSecRegistrantError(DataFetchError):
    """Raised when no SEC registrant uses the symbol, as for an index or a listing abroad,
    which then has no SEC filings to show rather than ones that failed to arrive."""


async def fetch_sec_filings(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> list[SecFiling]:
    """The company's SEC filings of the last 90 days, newest first, from EDGAR.

    Raises:
        DataFetchError: If EDGAR cannot be reached or has no such company.
    """
    from app.data.sec_edgar import (
        SUBMISSIONS_URL,
        CompanyNotFoundError,
        cik_for,
        edgar_client,
        edgar_get,
    )

    try:
        async with edgar_client() as edgar:
            cik = await cik_for(symbol, edgar)
            submissions = (await edgar_get(edgar, SUBMISSIONS_URL.format(cik=cik))).json()
    except DataFetchError:
        raise
    except CompanyNotFoundError as exc:
        raise NotSecRegistrantError(f"{symbol} is not registered with the SEC.") from exc
    except Exception as exc:  # EDGAR's lookups raise their own error types.
        raise DataFetchError(f"EDGAR's filings of {symbol} could not be fetched: {exc}") from exc
    return parse_submissions(submissions, cik, today - timedelta(days=FILING_DAYS))


async def fetch_company_filings(
    cik: int, since: date, client: httpx2.AsyncClient
) -> list[SecFiling]:
    """The filings of the SEC registrant ``cik`` on or after ``since``, newest first, from
    its EDGAR submissions: one keyless request, on a client from
    :func:`app.data.sec_edgar.edgar_client`.

    Raises:
        DataFetchError: If EDGAR cannot be reached or has no such registrant.
    """
    from app.data.sec_edgar import SUBMISSIONS_URL, edgar_get

    try:
        submissions = (await edgar_get(client, SUBMISSIONS_URL.format(cik=cik))).json()
    except Exception as exc:  # EDGAR's lookups raise their own error types.
        raise DataFetchError(f"EDGAR's filings of CIK {cik} could not be fetched: {exc}") from exc
    return parse_submissions(submissions, cik, since)


def _reason(name: str, error: BaseException) -> str:
    if isinstance(error, NotSecRegistrantError):
        # Such as "SEC filings, since ^GSPC is not registered with the SEC".
        return f"SEC filings, since {str(error).rstrip('.')}"
    if name == "SEC filings":
        return "SEC filings could not be fetched from EDGAR"
    if isinstance(error, ProviderPlanError):
        return f"your Finnhub plan does not cover {name}"
    if isinstance(error, FinnhubRateLimitError):
        return f"{name} hit Finnhub's rate limit"
    return f"{name} could not be fetched"


async def fetch_alternative(
    symbol: str, today: date, client: httpx2.AsyncClient | None = None
) -> AlternativeRecords:
    """``symbol``'s lobbying, government contracts, patents, and SEC filings.

    Raises:
        ProviderNotConfiguredError: If the user has no Finnhub key, or it is rejected.
    """
    symbol = symbol.strip().upper()
    keyed = finnhub_key() is not None

    async def without_key() -> None:
        raise ProviderNotConfiguredError("needs a Finnhub key")

    siblings: list[str] | None = None

    async def any_class[T](fetch: Callable[[str, date, Any], Awaitable[list[T]]]) -> list[T]:
        """``fetch``'s records for ``symbol``, or, when it has none, for the first of the
        company's other share classes that has some: Finnhub keeps Alphabet's patents and
        lobbying under GOOGL alone, so GOOG's answer is empty."""
        nonlocal siblings
        found = await fetch(symbol, today, client)
        if found:
            return found
        if siblings is None:
            siblings = (await share_classes(symbol))[:MAX_SHARE_CLASSES]
        for other in siblings:
            if found := await fetch(other, today, client):
                return found
        return found

    results = await asyncio.gather(
        any_class(fetch_lobbying) if keyed else without_key(),
        any_class(fetch_contracts) if keyed else without_key(),
        any_class(fetch_patents) if keyed else without_key(),
        fetch_sec_filings(symbol, today, client),
        return_exceptions=True,
    )
    if not keyed and isinstance(results[3], BaseException):
        raise ProviderNotConfiguredError(
            "Lobbying, government contract, and patent data come from Finnhub on your own "
            "key: add it in Settings."
        )
    parts: dict[str, Any] = {}
    missing: list[str] = []
    # Every part without a key is named in one reason, not one each.
    unkeyed: list[str] = []
    for key, name, result in zip(
        ("lobbying", "contracts", "patents", "filings"), PART_NAMES, results
    ):
        if isinstance(result, ProviderNotConfiguredError):
            if not keyed:
                unkeyed.append(name)
                continue
            raise result
        if isinstance(result, DataFetchError):
            missing.append(_reason(name, result))
        elif isinstance(result, BaseException):
            raise result
        else:
            parts[key] = result
    if unkeyed:
        verb = "needs" if len(unkeyed) == 1 else "need"
        missing.insert(0, f"{listed(unkeyed)} {verb} a Finnhub key, which you can add in Settings")
    # Finnhub refused all three for a listing abroad: one reason, with the US listing.
    if all(isinstance(result, ProviderPlanError) for result in results[:3]) and (
        hint := await finnhub_abroad_hint(symbol, "lobbying, government contracts, and patents")
    ):
        missing = [hint.rstrip(".")] + missing[3:]
    return AlternativeRecords(symbol=symbol, missing=missing, **parts)
