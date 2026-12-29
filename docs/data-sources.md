# Market data sources

**In short:** for most people, a free [Tiingo](https://www.tiingo.com) key (prices) and a
free [Finnhub](https://finnhub.io) key (news, company data, and the calendar) cover nearly
everything. Public sources with no key fill in more: SEC filings for financial statements
and fund holdings, and the Treasury and Federal Reserve for rates. Each kind of data tries
every key you have, cheapest first, so a paid plan adds what a free one lacks. **Settings →
Keys** shows what your keys cover.

This page is the detailed reference behind that. The most useful parts:

* [The cheapest order for each kind of data](#the-cheapest-order-for-each-kind-of-data)
* [What each free plan covers (tested)](#what-each-free-plan-covers-tested)
* [Each feature with one key alone: Finnhub and Tiingo](#each-feature-with-one-key-alone-finnhub-and-tiingo)
* [Paid plans that fill the gaps](#paid-plans-that-fill-the-gaps) and
  [what has no free source](#what-has-no-free-source)
* [Keyless public sources](#keyless-public-sources)
* [What Claude's Picks are given, and what it costs](#what-claudes-picks-are-given-and-what-it-costs)

Which provider can supply each kind of market data PyQxel uses, on free and paid plans,
and in what order to try them. It was written to replace yfinance and Nasdaq's public
screener feed, which are unlicensed, with licensed sources; since December 2, 2026,
PyQxel uses neither, for any account.

Checked on **November 2, 2026**: every free plan was tested with a real free key, and
paid plans were read from the providers' pricing pages where those could be read. ETFs,
funds, and listings abroad were tested again on **November 5, 2026** (VOO, QQQM, SPY,
SAP.DE, VOD.L, 7203.T, and ASML), with no fallback; FMP could not be, since
the free key had used its day's requests.
Prices and coverage change, so recheck before relying on a figure, especially the ones
marked _unverified_.

## How PyQxel may use each source

Every plan below, free or paid, is for **personal use**. Each provider forbids showing
its data to anyone but the key's owner without a separate commercial agreement.

So PyQxel follows these rules:

- **Each user brings their own keys.** A user's requests run on their own keys, and
  data one user's key fetched is never shown to another user. The app already works
  this way, and must keep doing so.
- **Shared data uses only public sources.** Anything every account sees, such as the
  screener's shared first stage, may come only from public sources:
  - **SEC EDGAR:** US government data, free to reuse.
  - **European Central Bank reference rates:** free to reuse, as long as the ECB is
    credited.

## Keyless public sources

Data that needs no key never spends one: PyQxel asks these sources first, wherever they
can answer. Their terms were read on **November 6, 2026**, with a for-profit app in mind.
None of this is legal advice; recheck before launching commercially.

| Source | Key? | Reuse, including commercial | Used for | Status |
| --- | --- | --- | --- | --- |
| **SEC EDGAR** | None; at most 10 requests a second (PyQxel starts no more than 8 a second, and asks a refused one again while the run may wait), with a User-Agent naming the app and a contact | "Information presented on sec.gov is considered public information and may be copied or further distributed ... without the SEC's permission"; citation requested. "SEC" and "EDGAR" are trademarks | Financial statements, filings text, the screener's listings and industries, fund holdings (N-PORT), **a stock's sector and industry**, **its list of recent filings** | In use; the last two added November 6, 2026 |
| **US Treasury** daily bill rates and par yield curve (home.treasury.gov) and **FiscalData** API | None | A work of the US government, so public domain; FiscalData: "available to copy, adapt, redistribute, or otherwise use for non-commercial or commercial purposes" | **The interest cash earns in backtests** (4-week bill, daily since 2002); **the yield curve given to Claude's reports, picks, and reviews** (`app/data/economy.py`; tested November 20, 2026) | Bills added November 6, the curve November 20, 2026 |
| **Federal Reserve Board** H.10 exchange rates and H.15 interest rates | None | "Information on Board's website is in the public domain and may be copied and distributed without permission"; cite the Board | **Exchange rates for currencies the ECB does not publish** (23 currencies, such as the Taiwan dollar; released weekly) | Added November 6, 2026 |
| **European Central Bank** reference rates | None | Free reuse, commercial or not, quoting "Source: ECB statistics" and leaving the data unchanged | Exchange rates | In use |
| **Federal Reserve** FOMC calendar | None | Public domain, as above | Markets page | In use |
| **BLS** (inflation, jobs) | None for API v1: 25 requests a day per server; a free key gives 500 | Public domain; cite BLS and the date retrieved, and say BLS cannot vouch for derived analyses (`EconomyContext.sources` carries both) | **Consumer prices, core prices, unemployment, and payrolls for Claude's reports, picks, and reviews**: one query for all four series, kept 12 hours (tested November 20, 2026) | Added November 20, 2026 |
| **World Bank** indicators | None; "reasonable request volume" | CC BY 4.0 with attribution "The World Bank: Dataset name: Data source"; some indicators belong to third parties | Nothing yet: global macro data | Candidate |
| **USAspending.gov** | None | US government data; no license stated | Could replace Finnhub's government contracts | Candidate |
| **Senate lobbying disclosures** (lda.gov) | None at 15 requests a minute; a free key gives 120 | "Data ... do not, and should not, include controls over its end use"; cite the date retrieved | Could replace Finnhub's lobbying data | Candidate |
| **FRED** (St. Louis Fed) | The API needs a free key; keyless downloads are for personal use only | **Not for a for-profit app:** "use the FRED Services for any commercial use" needs "the prior written consent of the Bank"; storing or caching FRED data is prohibited; third-party series need their owners' permission | Nothing | **Not used** |
| **Ken French's data library** | None | Copyright Kenneth R. French; no license stated | Factor models; cash interest only before 2002 | In use; **a commercial launch needs his permission or another source** (below) |

### FRED and backtesting

FRED cannot back a for-profit app's backtests. Its terms allow commercial use only with
the Bank's written consent, forbid storing or caching its data (which a backtest needs),
and leave each third-party series to its owner: the S&P 500 and Nasdaq index series, for
example, are their publishers' and need their permission. The parts a backtest needs come
from FRED's own sources instead, which allow it:

- **Cash interest:** the Treasury's daily bill rates, current to the last business day,
  where Ken French's one-month rate is a month or more behind.
- **Benchmarks and index history:** no keyless source allows commercial use; the S&P 500
  and Nasdaq indexes are licensed by their publishers. A benchmark is an ETF (SPY, QQQ) on
  the user's own price-history key.

### Factors without Ken French's library

No provider on a user's keys publishes factor returns, and other free factor libraries
(such as AQR's) carry the same kind of copyright. So when Ken French's library is not
used, or cannot be reached, the factors are estimated from ETF prices on the user's own
price-history key (`app/data/etf_factors.py`), with the Treasury's bill rate as the
risk-free rate: market SPY, size IWM over IVV, value IWD over IWF, momentum MTUM over IVV
(since 2013), profitability QUAL over IVV (since 2013). No ETF stands in for the
investment factor, so the five-factor model falls back to the market factor alone. Results
say they are ETF estimates. Since size, value, and momentum estimates are rough, a server
can offer the market factor alone instead, which SPY tracks closely: fits then report a
market beta, alpha, and R², and say the other factors are left out.

Checked November 6, 2026, five years of daily returns, Carhart model:

| Stock | Source | Market | Size | Value | Momentum | R² |
| --- | --- | --- | --- | --- | --- | --- |
| AAPL | Ken French | 1.11 | −0.35 | −0.16 | −0.20 | 0.53 |
| AAPL | ETF estimate | 1.09 | −0.10 | −0.31 | −0.59 | 0.58 |
| VTV | Ken French | 0.79 | −0.04 | 0.41 | −0.06 | 0.88 |
| VTV | ETF estimate | 0.93 | 0.00 | 0.54 | 0.07 | 0.97 |

Market betas agree closely; the others point the same way but differ in size, since the
academic factors are long-short portfolios and the ETFs long-only funds. The market factor
itself is near-identical: over the year to November 2026, SPY's daily return over the
bill rate correlated 0.993 with Ken French's, and AAPL's market-only beta was 0.59 from SPY
against 0.64 from Ken French's.

### Not replaced, and why

- **Insider trades:** the SEC's Form 4 filings are keyless, but each trade is its own
  filing, so a stock's 90 days take dozens of requests and seconds to read, where
  Finnhub's free plan answers in one with no daily cap. Finnhub stays first.
- **Prices, quotes, and market caps:** no public source publishes them.

## What replaced yfinance and Nasdaq's feed

Both were removed on December 2, 2026. Each kind of data they supplied now comes from:

| Kind of data | Where PyQxel uses it | Source now |
| --- | --- | --- |
| Daily prices, US stocks, ETFs, and funds | Charts, volatility, factors, backtests, portfolio models | The user's keys (Tiingo free: 30+ years of any US symbol) |
| Daily index levels (e.g. ^GSPC) | Stock page, comparisons | EODHD (free: a year); further back, the ETF that tracks the index (SPY, QQQ, DIA, IWM, and others) through Tiingo, with a notice saying so |
| Daily prices, international listings | Any non-US symbol | EODHD (a year), then Alpha Vantage (100 days), on the exchanges they list; see [Listings abroad](#listings-abroad) |
| Intraday bars | Stock page chart, intraday backtests | Tiingo's free 5-minute IEX bars, from which 15- to 90-minute bars are built (IEX volume only) |
| Quotes | Holdings, stock page | Finnhub (free plan, US), then the other keys |
| Company info: name, sector, industry, market cap, type | Stock page, portfolio sectors, cash detection | FMP, Finnhub, Tiingo, and EODHD; sectors from the SEC's industry codes |
| Exchange rates | Converting foreign filers' financials to dollars | The ECB, then the Federal Reserve's H.10 (both keyless), then FMP, Tiingo, and Alpha Vantage |
| Screener: market caps, sectors, industries, and prices | The screen, AI reports' peers, search, and the earnings calendar's sizes | Each user's own nightly universe (Finnhub and their price keys, sectors from SEC industry codes). A shared universe is built only with a licensed FMP key (`SCREENER_FMP_API_KEY`); one built from yfinance and Nasdaq's feed before December 2026 was dropped |
| Financial statements | Fundamentals, valuation, screener | SEC EDGAR (public; no change needed) |

**What no free key replaces:** full-market intraday volume, prices
on exchanges no free plan lists (Tokyo, Hong Kong, India, Milan, Singapore), history
abroad beyond a year, and sectors and market caps of listings abroad. The app names the
key or plan that would give each, and a US listing that stands in where one exists.

## What each free plan covers (tested)

The cells below record what happened when each free key requested that kind of data.

| Kind of data | FMP | Finnhub | Alpha Vantage | Tiingo | EODHD |
| --- | --- | --- | --- | --- | --- |
| Daily, US stock | Popular large caps only (AAPL, MSFT, PLTR, KO, F); refused for small caps (IJR, AEHR, SMTC, CRCL). 5 years, adjusted. | None | Last 100 days, unadjusted | **Any symbol, 30+ years, adjusted** | Any symbol, last 1 year, adjusted |
| Daily, ETF | SPY yes; VOO and IJR refused | None | Last 100 days | **Yes, 30+ years** | Last 1 year |
| Daily, mutual fund | Refused | None | Last 100 days | **Yes** | Last 1 year |
| Daily, money-market fund | Refused | None | Not tested | **Yes** | Last 1 year |
| Daily, index (S&P 500 level) | Refused (quote only) | None | Premium | None (use an ETF such as SPY) | **Last 1 year** |
| Daily, international | Refused | None | Last 100 days, unadjusted, on its own suffixes (SAP.DEX, VOD.LON); none for Tokyo | Chinese A-shares only | **Last 1 year on the exchanges it lists** (SAP.XETRA, VOD.LSE); it lists none in Tokyo, Hong Kong, or India |
| Intraday bars | None | None | Premium | **5-minute bars from IEX** (IEX volume only) | None |
| Quote, US | Large-cap sample | **Yes, real time** (ETFs and ADRs too: VOO, ASML) | End of day only | Yes (Tiingo's last price) | Yes, 15–20 min delayed |
| Quote, international | Refused | Refused (SAP.DE) | Yes on its suffixes (SAP.DEX) | None | Delayed (VOD.LSE) |
| Company info, US | **Sector, industry, market cap, beta, 52-week range, and whether it is an ETF or fund, for any US listing** (`profile`: AEHR, IJR, QQQM, VFIAX, and SPAXX answered, December 4, 2026; it was the sample only before) | **Industry and market cap, any US stock**; for an ADR, the home listing's (ASML.AS, in euros); nothing for ETFs | Premium | Name for any US stock, ETF, or fund; **whether it is a stock, ETF, or mutual fund** (its search); sector, industry, and market cap only for the Dow 30 | Name, exchange, currency, and type from its search (1 call); fundamentals refused |
| Company info, international | Refused | Refused (SAP.DE) | Name and currency from its search | None | **Name, exchange, currency, and type** from its search |
| ETF and fund holdings and costs | Refused (`etf/info`, `etf/holdings`, `etf/sector-weightings`, `etf/country-weightings`, `etf/asset-exposure`, December 4, 2026) | Refused (`etf/profile`, `mutual-fund/profile`; again December 9, 2026) | **Yes for ETFs (`ETF_PROFILE`): net assets, expense ratio, yield, turnover, inception, leverage, sectors, and every holding**; nothing for mutual funds (an empty answer for VFIAX and FXAIX, November 11, 2026) | Refused: its fund fees are for enterprise clients only | Refused (fundamentals) |
| Quote, mutual fund | Latest NAV in its `profile` (VFIAX); `quote` not tested | Refused (VFIAX) | Not tested | **Yes (last NAV, e.g. VFIAX)** | Not tested |
| List of every US ETF | Refused (`etf-list`, December 4, 2026) | **Yes (`stock/symbol`): 6,626 exchange-traded products, 5,700 of them on US exchanges, in one request** | None | Its public ticker file | None |
| Exchange rates | Quote only | Refused (`forex/rates`, December 9, 2026) | **Current rate**, plus 100 days of history | **Current rate (`fx/top`, the mid of bid and ask) and daily history, 5+ years**, for every major pair, the Taiwan dollar included (December 9, 2026) | Last 1 year |
| Screener: bulk market caps or sectors | Refused | One call per stock (see below) | None | None | None |
| Screener: per-stock metrics | None | **Yes: market cap, P/E, P/S, beta, 5-day and 13/26/52-week returns (no one-month one), 3-month return volatility, average volume, 52-week high and low, margins, ROE**; for an ETF, the returns, volatility, beta, volume, and 52-week range | None | None | None |
| A company's peers (competitors) | **Yes (`stock-peers`): names and market caps, for any US stock tested (KO, CRWD, outside its price sample), listings abroad mixed in (December 2, 2026)** | **Yes (`stock/peers`): same-industry US companies, by symbol** | No peers endpoint | No peers endpoint | No peers endpoint (fundamentals refused) |
| News, company and market | Not tested | **Yes: two weeks of any US company's news, and the market's by category** | Premium only: `NEWS_SENTIMENT` answered "This is a premium endpoint" on a free key that served `GLOBAL_QUOTE` (November 20, 2026) | Refused: "You do not have permission to access the News API" (December 9, 2026), though its pricing table ticks news on both plans | Not tested |

**Free-plan limits:**

| Provider | Limit | When it resets |
| --- | --- | --- |
| FMP | 250 requests a day, and 512 MB of data over a rolling 30 days (its dashboard, December 4, 2026). The audit plus a day of use reached the requests. | Not published; PyQxel counts days from midnight UTC, and the data over the last 30 days |
| Finnhub | 60 requests a minute, no daily cap; at most 30 a second on every plan. Its US market data plans allow 150 (Basic, $49.99 a month), 300 (Standard, $129.99), or 900 (Professional, $199.99) a minute, and All-In-One 300 a minute for fundamentals, as search results quote its pricing page (the page itself needs a browser). | Every minute |
| Alpha Vantage | 25 requests a day. | Not published; PyQxel counts days from midnight UTC |
| Tiingo | 50 requests an hour, 1,000 a day, 500 different symbols a month, 2 GB of data a month (its dashboard's allocation, December 4, 2026; its pricing page said 1 GB). | Hourly; daily at midnight EST; monthly on the 1st at midnight EST. "We do not rate limit to minute or second." |
| EODHD | 20 calls a day (an intraday request costs 5 calls, fundamentals 10), plus a one-time bonus of 500 extra calls; 1,000 requests a minute. | Daily at midnight GMT, zeroed by the first request after it; every minute |

## Usage each provider reports

Settings shows each key's use against its plan's limits. Where a provider reports usage,
those figures count every use of the key, inside PyQxel or not; where it does not, PyQxel
shows its own count of the requests it sent, labeled as such (`app/data/usage.py`).
Checked against the providers' documentation on November 5, 2026, and against Tiingo's and
FMP's dashboards on December 4, 2026 (FMP's calls matched exactly):

| Provider | What it reports |
| --- | --- |
| EODHD | `GET /api/user` (costs no calls): `apiRequests` on `apiRequestsDate`, `dailyRateLimit`, `extraLimit`. Every answer carries `X-RateLimit-Limit` and `X-RateLimit-Remaining` for the current minute; a 429 carries `Retry-After`. |
| Finnhub | `X-Ratelimit-Limit`, `X-Ratelimit-Remaining`, and `X-Ratelimit-Reset` headers for the minute, as seen on live answers; its rate-limit page could not be read. PyQxel paces each key by the limit these headers give (92% of it for pages, 85% for the nightly refresh), so a paid plan's key is used at its own pace and the nightly refresh finishes, and costs, that much less. Every request starts no faster than 25 a second, under Finnhub's cap of 30 a second, which the requests waiting for a new minute once passed all at once. A 429 is asked again once Finnhub's pause is over, while the run may still wait: a report the person waits for, within its wait, and a scheduled or background list, for as long as it has left. The nightly refresh sends each minute's share in one burst, under Finnhub's 30 a second, at least 61 seconds after the last, and stores the answers between bursts. Each limit Finnhub reports is remembered for 30 days and shared through Redis, and a refresh in bursts also keeps it with its progress, so a new instance, or tonight's first burst, sends a paid plan's minute from its first request. A key whose limit no answer has reported yet is paced as a free one, and its burst grows to the plan's own as soon as the first answer says it. |
| Anthropic | `anthropic-ratelimit-requests-*`, `-input-tokens-*`, and `-output-tokens-*` headers (`limit`, `remaining`, and `reset` as an RFC 3339 time). They refill continuously. Monthly spend is shown only in its Console. |
| Tiingo | Nothing: no usage endpoint or headers. Its account page (tiingo.com/account/api/usage) shows the hour, the day, and the month's bandwidth. |
| FMP | No headers (checked December 4, 2026). Its dashboard (site.financialmodelingprep.com/developer/docs/dashboard) shows calls today and bandwidth over 30 days; PyQxel counts its own. |
| Alpha Vantage | Nothing: no usage endpoint, headers, or dashboard for a free key. |

### Each part of the app's share of a key

Under each key in Settings, a dropdown lists the parts of the app that can use it (Stock
pages, Markets, Portfolio, Backtest, Claude's Picks, and ticker search), each with a
checkbox, on by default, and a daily limit on its requests. The browser tags each request
with its part (`X-PyQxel-Feature`), leaves out a key turned off for it, and sends that
part's limits (`X-PyQxel-Key-Limits`). The server counts each part's requests on each key
by the provider's own day (`provider_feature_usage`), leaves a key out once that part has
made its day's limit as each request starts, and names it in `X-PyQxel-Held-Back`, so the
error the page shows says why. The nightly refresh and scheduled picks run on the keys
stored for them, with their own limits, and are not counted.

A key that has used its plan's requests for the moment answers 429 with `Retry-After`, and
its message says which key, why (for Finnhub: everything PyQxel asks on the key shares its
requests a minute, including the nightly refresh while it runs), and when it works again.
The browser waits that long and tries once more by itself when it is a minute or less.

## Listings abroad

A symbol abroad carries its exchange's Yahoo-style suffix (SAP.DE, VOD.L, 7203.T), and
each provider names it its own way: EODHD as SAP.XETRA and VOD.LSE, Alpha Vantage as
SAP.DEX and VOD.LON. PyQxel asks a provider only for the exchanges it lists
(`app/data/fetcher.py: provider_covers`), so no request, nor any of a free plan's few, is
spent on one that cannot answer:

| Exchanges | EODHD | Alpha Vantage |
| --- | --- | --- |
| London, XETRA, Toronto, TSX Venture, Shanghai, Shenzhen | Yes | Yes |
| Lisbon | Yes | Yes |
| India (BSE) | No | Yes |
| Frankfurt, Paris, Amsterdam, Brussels, Swiss, Madrid, Nordic, Dublin, Vienna, Warsaw, Prague, Athens, Budapest, Cboe Canada, Mexico, São Paulo, Buenos Aires, Santiago, Korea, Taiwan, Jakarta, Thailand, Malaysia, Australia, Johannesburg | Yes | No |
| Tokyo, Hong Kong, India (NSE), Milan, Singapore, New Zealand, Istanbul, Tel Aviv, Saudi Arabia | No | No |

EODHD's list is from its exchange list, read with the free key; Alpha Vantage's from its
documentation and search (a free key quoted SAP.DEX and nothing for 7203.TYO). Prices
abroad are in the exchange's currency, London's in pence (GBX); a portfolio converts them
to dollars at the latest ECB reference rate.

A depositary receipt such as ASML trades in the US, in dollars, so the US providers cover
it. Finnhub's profile of one describes the home listing (ASML.AS, in euros), so PyQxel
keeps its name and industry, prices it in dollars, and converts its market cap.

Finnhub mixes currencies in what it says of a foreign company, and its answers do not say
so. Checked against a free key for 45 companies on December 24, 2026:

| Figure | Its currency | What PyQxel does |
| --- | --- | --- |
| Market cap | The exchange's of the listing it answers with: pounds for AstraZeneca (AZN.L), dollars for Alibaba (BABA) | Converts it (the profile's own `currency` is the one the company reports in, not this one) |
| Estimates in the earnings calendar | The one the company reports in: tenge for Kaspi.kz (KSPI). The calendar lists only foreign companies whose main listing is in the US | Converts them, so each company is also sized rightly |
| One company's EPS and estimates | The profile's `estimateCurrency`, for one share of the home listing | Shows them in that currency, and tells Claude which |
| EPS, book value, and dividend per share in the basic financials | The one the company reports in, for one home share | Leaves them out |
| Enterprise value | That of the statements Finnhub holds | Converts it when the filings and the listing agree, else leaves it out |
| Indicated dividend | The home price's unit, such as pence | Uses Finnhub's own dividend yield |

Which companies are foreign, and what each reports in, comes from the filings the
screener's weekly rebuild stores (`app/data/foreign.py`), so it costs no request. Finnhub
agreed on the currency for 33 of the 34 checked against it; the exception was Infosys, whose
estimates are in rupees. Alpha Vantage's calendar gives every estimate in dollars.

## ETFs and funds

- **Prices:** Tiingo's free plan covers US ETFs, mutual funds, and money-market funds,
  30+ years, adjusted. Its company profile has no price, so the snapshot takes the price
  from the cheapest quote (Finnhub's free real-time quote covers ETFs).
- **Kind:** Tiingo's search tells a stock from an ETF or a mutual fund, and its fund names
  mark money-market funds, which the portfolio counts as cash.
- **What a fund holds and costs:** Alpha Vantage's free `ETF_PROFILE` gives net assets,
  expense ratio, yield, turnover, inception, leverage, sector weights, and holdings. A
  company's figures (market cap, sector, earnings, analyst ratings, insider trades) do not
  apply to a fund, and the app says so instead of showing blanks.
- **Screener:** each user's nightly refresh adds the ETFs on US exchanges from Finnhub's
  free symbol list, with Finnhub's free basic financials for each, one request per ETF.
  Once a week it checks all of them (about two more hours at 50 a minute); the other nights
  only those already in the user's universe (about 30 to 50 minutes), so a new or newly
  traded ETF joins within the week. Those that could clear the dollar volume floor even at
  their 52-week high are kept and share the price histories with the stocks.
- **Prices in the nightly refresh:** an ETF without a price history, and a stock with
  neither a history nor SEC shares outstanding, needs a price. In a refresh of every US
  stock or ETF, these come from Tiingo's IEX snapshot on the user's Tiingo key: one
  request (`iex/` with no ticker) gives the last price of about 15,000 US stocks and ETFs
  that traded in the latest session (34,651 rows in all, the rest older and left out). It
  is about 10 MB, 1 MB compressed, and names no ticker, so it counts toward none of the
  free plan's 500 symbols a month (tested December 4, 2026: new symbols' histories still
  worked after it). After the close its last price equals Tiingo's official daily close.
  Without a Tiingo key, and for symbols the snapshot lacks, each price is a Finnhub quote,
  one request each: about an hour and a half of a free Finnhub key's pace for every ETF.
  The snapshot is taken as the refresh starts, so it does not take one of a free Tiingo
  plan's 50 requests an hour from the price histories that come hours later.
- **One-month return:** no free source gives it for every stock without a request each.
  The nightly refresh fills it from the price histories a user's keys allow, and Claude's
  Picks fetches a history for the holdings and up to 25 of the likeliest picks still
  without one: about half of a free Tiingo key's 50 requests an hour, and about 100 of its
  500 symbols a month for a list made each week. The three-month return costs nothing
  more: Finnhub's basic financials, already fetched for each stock, hold a 13-week one.
- **Mutual funds:** Tiingo's free plan prices them (its last NAV) and gives their history;
  Finnhub's free plan refuses them. Their holdings come from their SEC filings (below).

## What funds hold: SEC N-PORT filings

Every US mutual fund and ETF reports its whole portfolio to the SEC on Form N-PORT, and
the SEC publishes the quarter-end reports about 60 days later. They are public, so PyQxel
reads them with no key and may show them to every account (`app/data/fund_filings.py`):

- **Ticker to fund:** the SEC's `company_tickers_mf.json` maps each share class to its fund
  ("series"); VOO and VFIAX are two classes of one fund. Unit investment trusts such as
  SPY do not file N-PORT. Ticker search uses it too, so a fund is found with no key; it
  gives no names, so about fifty widely held funds are named in the code
  (`POPULAR_FUND_NAMES`) and the rest show as "Mutual fund or ETF".
- **Latest filing:** EDGAR's feed of the series' `NPORT-P` filings (asked for 10 at a
  time: since November 2026 EDGAR refuses any page size but 10, 20, … 100, or 500), then the filing's
  `primary_doc.xml`: every holding's name, CUSIP, value, share of net assets, kind of asset
  (stock, bond, mortgage-backed, cash) and issuer (company, Treasury, agency,
  municipality), and a bond's maturity and coupon. Holdings carry no tickers, so they are
  matched to listed companies by name.
- **Size and age:** about 0.5 MB for an S&P 500 fund, 20 MB and 17,000 holdings for a
  total bond market fund; parsed in under a second and summarized, the summary kept for a
  week. Tested November 6, 2026: VFIAX (as of June 30), FXAIX (August 31), and VBTLX
  (June 30, 98.8% bonds).

The same filings give the **S&P 500's and the Nasdaq-100's companies**, whose official
lists their owners license: IVV holds the S&P 500 and QQQM the Nasdaq-100 (SPY and QQQ are
unit investment trusts, which file none). The screener refresh's shared SEC stage reads
both each day and stores the companies, so a screen or Claude's Picks narrowed to the
S&P 500, and a user's nightly refresh of either index, read them from the database with no
SEC request (`app/data/index_members.py`). Names are matched without EDGAR's
state suffixes (`APPLIED MATERIALS INC /DE`), punctuation, and legal endings, run together
or in either order, with a few renamed companies listed by hand (GE Aerospace, still
General Electric at the SEC). Tested December 2, 2026: 501 of IVV's 503 companies
(September 30) and 101 of QQQM's 102 (August 31) matched; those left out (Warner Bros.
Discovery and Kenvue) were taken over since. The filing does not say which of a
company's listings it holds, so the refresh keeps as many of its listings as the fund holds
share classes, the most traded first (GOOG and GOOGL, not the GOOGM notes). A company that
joined or left the index shows up a quarter or two late.

**International stocks** in a user's nightly refresh are foreign companies listed in the US:
those whose latest report with the SEC is a 20-F or 40-F (a foreign private issuer's, as
behind every ADR), or whose financials are in a currency other than the dollar
(`app/db/screener.py: foreign_companies`). Both come from the weekly bulk rebuild of the
SEC's company facts, so they need no request of their own. Listings on exchanges abroad
are not included: Finnhub's free plan has no figures for them, and a ticker abroad a user
adds (7203.T) is refreshed through its company's US listing (TM) when Finnhub's and
Tiingo's searches find one.

**Foreign companies' half-year and quarterly results** come from the SEC too, where a
company tags them on a Form 6-K (AerCap, Shell, and Arm do; TSMC and Novo Nordisk no longer
do, so theirs stay a year's). Checked December 28, 2026 on 38 foreign companies: 12 had a
tagged 6-K newer than their annual report. Company facts often leaves a 6-K out, and
it is then read from the filing itself on the Stock page, and in the screener's weekly
rebuild once a US GAAP company's figures are 135 days old.

From the holdings, PyQxel weights the companies' own figures into the fund's
(`app/stats/fund_stats.py`): P/E and price to sales as harmonic means, margins, return on
equity, growth, and market cap as weighted means, and sectors from the companies' SEC
industry codes. The figures come from the user's own screener where it has the company,
and otherwise from Finnhub's free basic financials for the 25 largest holdings.

## Keeping each user's price history

PyQxel keeps the daily prices it fetched on a user's own keys, for that user alone
(`app/db/price_store.py`), so a page or backtest does not spend a request on prices it
already has. The first fetch asks for ten years (or more, for the longest window), and
later fetches ask only for the days since, with some overlap to follow dividends and
splits. What the terms say about keeping data:

| Provider | Terms on keeping data |
| --- | --- |
| EODHD | "Non-Professional Users are permitted to store, manipulate, and analyze the data for private, non-commercial purposes." |
| Tiingo | Data "is for internal and personal use only. You may not redistribute the data in any form." Storing is not addressed; its terms page could not be read. |
| Finnhub | "All data must be deleted should your subscription to that data ends." Its free plan serves no history, so none is kept. |
| FMP | Not known: its terms page refuses automated reading. |
| Alpha Vantage | Not known: its terms could not be read. |

So stored prices are shown only to the user whose key fetched them, and only while their
requests carry a key for that provider; rows unread for 30 days are deleted, as is
everything when the user deletes it in Settings or deletes the account. Nightly screener
refreshes, which fetch thousands of histories, keep none.

## Paid plans that fill the gaps

These are monthly prices for individuals. Like the free plans, they are for personal use
only.

| Provider | Plan | Price a month | Adds |
| --- | --- | --- | --- |
| EODHD | Historian (EOD All-World) | $19.99, or $16.58 billed yearly | 30+ years of daily prices for stocks, ETFs, funds, indices, and FX on every exchange. A bulk call returns a whole exchange's day at once. Delayed quotes. |
| EODHD | Active trader (EOD + Intraday) | $29.99 | The above, plus intraday bars (1-minute US bars since 2004), a screener with market cap and sector, and technical indicators. |
| EODHD | Fundamentals | $59.99 | Sector, industry, market cap, and financials worldwide. Prices not included. |
| EODHD | All-In-One | $99.99 | Everything above. |
| Tiingo | Power | $30 ($50 for internal business use) | 110,000+ symbols a month, 10,000 requests an hour, 100,000 a day, and 40 GB a month; its News API, three months back. Fundamentals beyond the Dow 30 are a separate add-on. |
| FMP | Starter | $29 _(unverified)_ | US stocks, 5 years of history, 300 requests a minute. |
| FMP | Premium | $69 _(unverified)_ | 30 years of history; UK and Canada. |
| FMP | Ultimate | $139 _(unverified)_ | Global coverage and bulk data. |
| Alpha Vantage | Premium | From $49.99 | Full adjusted history, intraday bars, and company overview. Real-time US data needs an extra entitlement. |
| Finnhub | Market data | From about $49.99 _(unverified)_ | Historical candles, analysts' price targets, ETF and mutual fund profiles and holdings, and more. |

## The cheapest order for each kind of data

**Paid plans move ahead.** The orders below are for keys on free plans, after the public
sources, which need no key and always come first. A paid plan changes what is cheapest: on a
plan with 100,000 requests a day, one request costs nothing that matters. So a key on a paid
plan that gives a kind of data in full is asked before every key with less room for that kind
of request, comparing the requests a day each plan's limits allow, and counting what a
request costs (EODHD takes five calls for intraday bars or news and ten for fundamentals).
Of two such plans, the one with more room goes first. An answer that gives less keeps its
place: FMP Starter's five years of prices, Finnhub's candles (not adjusted for dividends),
Tiingo's intraday bars (one exchange's volume), EODHD's delayed US quotes, and Alpha
Vantage's end-of-day ones. Finnhub also stays first for key metrics, signals, news, and
calendars, since its answers hold the most.

The plan is the one Finnhub's and EODHD's own answers report, or for the others the one
chosen in Settings under **Plan usage**. The browser sends it with each request
(`X-PyQxel-Key-Plans`), and background work reads it from the account's saved choices. It
only orders the keys: a plan that refuses a request is remembered for a day, and the next key
is asked. The code is `app/data/key_order.py`, tested for every mix of keys and plans.

For each kind of data, PyQxel should try the user's keys from cheapest to most expensive,
and use the first one that covers the request. "Free" means the provider's free plan.

| Kind of data | Order to try | With no paid key |
| --- | --- | --- |
| Daily, US stocks and ETFs | Tiingo (free) → FMP (free sample, or Starter) → EODHD (free 1 year, or Historian) → Alpha Vantage (free, 100 days unadjusted) | **Fully covered by a free Tiingo key**, within 500 symbols a month |
| Daily, mutual and money-market funds | Tiingo (free) → EODHD (free 1 year, or Historian) → Alpha Vantage (free, 100 days) | **Covered by Tiingo** |
| Daily, indices | EODHD (free 1 year, or Historian) → FMP (Starter or above) | **One year only.** For longer history, use an ETF that tracks the index (SPY for the S&P 500) through Tiingo |
| Daily, international | EODHD (free 1 year, or Historian $19.99) → Alpha Vantage (free, 100 days unadjusted) → FMP Premium or Ultimate → Finnhub (paid), each only for the exchanges it lists | **One year, at 20 requests a day,** on EODHD's exchanges. Full history needs EODHD Historian. Tokyo, Hong Kong, India (NSE), Milan, and Singapore have no free source |
| Intraday bars | Tiingo IEX (free) → EODHD Active trader ($29.99) → Alpha Vantage premium | **1- and 5-minute bars from Tiingo** (1-minute bars tested December 9, 2026), and 2- to 90-minute bars built from them (IEX's volume only). Full volume needs a paid key |
| Quotes, US | Finnhub (free, real time) → Tiingo (free) → FMP (free sample) → EODHD (free, delayed) → Alpha Vantage (free, end of day) | **Covered** |
| Quotes, international | EODHD (free, delayed; Historian for volume) → FMP (paid) → Alpha Vantage (free, on its exchanges) → Finnhub (paid) | 20 requests a day, then 25 |
| Kind of listing: stock, ETF, mutual, or money-market fund | FMP profile flags (free, any US listing) → Tiingo search (free, any US listing; reused for a week) → EODHD search (free) | **Covered** |
| ETF and fund holdings and costs | Alpha Vantage `ETF_PROFILE` (free; reused for a day) for costs and current holdings → Finnhub `etf/profile` or `mutual-fund/profile` with its holdings (paid; reused for a day; asked only when Alpha Vantage has no expense ratio, as for every mutual fund) → FMP `etf/info` and `etf/holdings` (paid) → EODHD fundamentals' `ETF_Data` or `MutualFund_Data` (paid), beside the SEC's N-PORT filings (public, no key) for every holding, the asset mix and bond figures | **Covered:** holdings for any mutual fund or ETF that files N-PORT, with no key; an ETF's costs at one of Alpha Vantage's 25 requests a day. **A mutual fund's costs need a paid Finnhub, FMP, or EODHD plan** |
| Figures of a fund's companies (for holdings-weighted P/E, margins, growth, size, sectors) | The user's own screener (no request) → Finnhub basic financials (free, one request per company, the 25 largest) | **Covered** |
| Screener: the US ETFs and their metrics | Each user's own Finnhub key (symbol list, then basic financials per ETF) | **Covered for that user** |
| Company info, US: name, sector, industry | FMP profile (free, any US listing, 250 requests a day) → Finnhub profile (free: industry, any US stock) → Tiingo meta (free: the Dow 30's sectors) → EODHD Fundamentals ($59.99) | **Covered**: a free FMP key gives sectors for any US stock |
| Market cap, US | FMP (free, any US listing) → Finnhub (free) → Tiingo daily fundamentals (free for the Dow 30; every stock with its fundamentals add-on) → the price times the SEC's shares outstanding (no key; a company with one listed share class) | **Covered**, even with only a price key such as Tiingo's |
| News, company and market | Finnhub (free; one request per company, cached ten minutes) → Tiingo's News API (Power plan; one request per company, three months back, and the general market's news; a free key's refusal is remembered a day) → FMP `news/stock` and `news/general-latest` (paid) → EODHD `news` (free, company news only, five of its 20 daily calls a request) → Alpha Vantage (paid; one market-wide feed of the latest 1,000 articles, kept fifteen minutes, serves every company and the market at once) | **Covered by Finnhub.** Alpha Vantage's feed reaches the most talked-about companies only; a free Alpha Vantage key has no news, is asked at most once a day to find out, and not at all once known to be free |
| A stock's peers and their figures (the Stock page's peer table and stock reports) | Names: Finnhub `stock/peers` (free, fetched with the stock's key metrics) and FMP `stock-peers` (free, kept a day), then the screener's stocks of the same industry nearest in size. Figures: the user's own screener (no request) → Finnhub basic financials (free, one request a peer, at most six, kept six hours) | **Covered** with a Finnhub key; with FMP alone, peers' names and market caps |
| Competitors in Claude's Picks and portfolio reviews | Names: the user's own screener, the same industry nearest in size (no request), and on longer waits Finnhub `stock/peers` (free, one request a stock, the likeliest picks or the holdings first, after every stock's news, signals, and calendar). Figures: the user's own screener alone | **Covered** with no key beyond the screener; Finnhub adds rivals the industry match misses |
| Company info, international | FMP (paid) → EODHD (Fundamentals $59.99 for sector and market cap; free search for name, currency, and type) → Alpha Vantage (free search) → Finnhub (paid) | **Name, exchange, and currency covered**; sector and market cap need a paid key |
| Exchange rates | ECB reference rates (public) → Federal Reserve H.10 rates (public) → FMP → Tiingo (free, every major pair, current) → EODHD `real-time` (free, every pair, delayed minutes) → Alpha Vantage | **Covered, with no key at all**, for every currency either publishes; a free Tiingo key adds the rest, and a current rate where the Fed's is a week old |
| Signals: analysts' ratings, earnings, insiders' trades, price target | Finnhub (free, every part but the price target) → for each missing part on its own: ratings from FMP `grades-historical` (free sample) → EODHD fundamentals (paid) → Alpha Vantage `OVERVIEW` (paid); earnings from FMP `earnings` (free sample) → Alpha Vantage `EARNINGS` and `EARNINGS_CALENDAR` (free) → EODHD `calendar/earnings` (paid); insiders from FMP (paid) → EODHD (paid) → Alpha Vantage `INSIDER_TRANSACTIONS` (free); the price target from FMP `price-target-consensus` (free sample) → EODHD → Alpha Vantage (paid) | **Covered by Finnhub**; without it, a free Alpha Vantage key gives earnings and insiders for any US company, and a free FMP key ratings and a price target for its sample. Insider sentiment is Finnhub's alone |
| Key metrics (Stock page, stock reports) | Finnhub basic financials (free) → FMP `key-metrics-ttm` and `ratios-ttm` (free sample, paid for every company) → EODHD fundamentals (paid) → Alpha Vantage `OVERVIEW` (paid) | **Covered by Finnhub**; a free FMP key covers its sample |
| Earnings and IPO calendars | Finnhub (free) → Alpha Vantage `EARNINGS_CALENDAR` and `IPO_CALENDAR` (free, every US company, three months in one request each) → FMP (earnings free for its sample; IPOs paid) → EODHD `calendar/earnings` and `calendar/ipos` (paid). Holidays and whether the market is open: the NYSE's rules (no key). Sizes come from the user's screener, else Finnhub's revenue estimates; Alpha Vantage gives none, so without a screener the S&P 500's companies are listed, unsized (members from SEC filings, no key) | **Covered** by a free Finnhub or Alpha Vantage key |
| Risk-free rate (cash interest in backtests) | US Treasury daily bill rates (public, since 2002) → Ken French's one-month rate (before 2002) | **Covered, with no key** |
| Sector and industry, US companies | SEC industry codes (public) → FMP → Finnhub → Tiingo → Alpha Vantage | **Covered, with no key**, for every SEC filer |

Sectors come from each company's SEC industry (SIC) code, mapped where most companies of
that code belong (`app/stats/sectors.py`). The standard classification investors know,
GICS, is licensed by MSCI and S&P and published nowhere free, and the keyed providers name
sectors their own ways (Finnhub's free plan gives an industry alone, one request a stock),
so no better source can sort a whole screener for free. Where a code's largest companies
belong elsewhere, narrower ranges correct it (travel booking is Consumer Discretionary,
health plans and laboratory instruments Health Care), and a few companies whose code is
shared with another kind of business are named one by one (CVS Health under drug stores;
Visa, Mastercard, and PayPal under business services).
| A company's SEC filings | SEC EDGAR (public) | **Covered, with no key** |
| Screener: listings, sectors, financials | SEC EDGAR (public), shared by every account | **Covered** |
| Screener: quality and steadiness (5-year average EPS and P/E on it, earnings swings, ROIC, net debt / EBITDA, Piotroski F-score) | SEC EDGAR (public) financials, through the same stand-ins as the rest (Finnhub's relay of the filings, then Alpha Vantage's statements); `app/stats/quality.py` | **Covered, with no key**; forward EPS needs analysts' estimates, which come from Finnhub's free basic financials instead (next row) |
| Screener: forward P/E and forward EPS | Finnhub's free basic financials (`forwardPE`), which each user's nightly refresh already asks for every stock, so they cost no extra request; forward EPS is the price over the forward P/E (`app/stats/screening.py: forward_metrics`) | Empty in a shared universe built with FMP alone, and for a stock with no estimate or an expected loss. Paid per-stock estimates from FMP or Alpha Vantage are not needed for the filter |
| Screener: forward EPS estimate changes over 1 and 3 months | No provider's free plan gives estimate revisions (FMP, Finnhub, and EODHD sell them per stock); PyQxel keeps its own weekly record of each stock's forward EPS from the refreshes above (`forward_eps_snapshots`, one row a stock and week shared by every universe, `app/db/estimate_revisions.py`) and compares it with 4 and 13 weeks before | Blank until 5 and 14 weekly readings exist; on December 9, 2026, a refresh on free Finnhub had forward EPS for 2,625 of 3,566 stocks (74%) and no ETF. Since forward EPS is the price over Finnhub's forward P/E, a move between Finnhub's price and the close adds a little noise, and the estimate jumps when it moves on to a new fiscal year |
| Screener: 1-week return, share of the 52-week high, and the best day of the last month | The daily closes each refresh already reads for returns and volatility (`app/stats/screening.py: price_metrics`); without a price history, Finnhub's free basic financials the refresh already asks for (`5DayPriceReturnDaily`, `52WeekHigh`). No new source and no extra request | The best day of the month needs a price history; the 52-week high stand-in is intraday, so its share reads a little lower |
| Picks: insiders' purchases and sales apart, and how many insiders bought | The insider trades the signals already fetch (row above), split by code. No new source | As the signals' insider trades |
| Screener: market cap, returns, beta, volatility, volume, and ratios the SEC financials lack | Each user's own Finnhub key (basic financials, 1 request per stock, about 70 minutes for 4,000 stocks); the SEC financials come first for valuation, margins, and growth, since Finnhub's are wrong for banks | **Covered for that user** |
| Screener: each listing's latest price (a full refresh's missing prices) | Tiingo's IEX snapshot (free, one request) → EODHD `eod-bulk-last-day/US` (paid; the free plan answered "Bulk requests are prohibited for free users") → FMP `batch-exchange-quote` for NASDAQ, NYSE, and AMEX (paid) → Finnhub quotes, one a listing | **Covered by Tiingo free** |
| Screener: daily prices for every stock (12-1 momentum, max drawdown, factor betas) | Each price-history key in turn, up to the night's limit the user sets for it: Tiingo (free 50 an hour; Power about 10,000) → FMP → EODHD → Alpha Vantage → Finnhub candles (a paid plan, chosen by the user; paced at its reported limit after the metrics; not adjusted for dividends) | **No free source for every stock**; a free Tiingo key covers the largest few hundred over a few nights |

## Each feature with one key alone: Finnhub and Tiingo

Checked on **December 9, 2026** by asking every endpoint below with the free keys, and by
reading each provider's documentation for its paid plans: Finnhub's OpenAPI description
(`finnhub.io/static/swagger.json`, whose `premium` field marks the paid endpoints) and
Tiingo's documentation and pricing pages. **Paid features are mock-tested only and
untested against the live paid services**, since no paid key was bought; they are marked
_(paid, untested)_.

Every Finnhub endpoint below that only a paid plan serves answered the free key with 403
("You don't have access to this resource"): `stock/candle`, `stock/price-target`,
`stock/upgrade-downgrade`, `stock/eps-estimate`, `stock/dividend2`, `etf/profile`,
`mutual-fund/profile`, `forex/rates`, and `calendar/economic`; a quote of `^GSPC` answered
"Market data subscription required for CFD indices". A 403 carries no rate-limit header.
PyQxel remembers such a refusal of a US symbol for every symbol on the key for a day
(`fetcher.FINNHUB_PREMIUM_PATHS`), so a free key spends one request a day finding out.

### Finnhub alone

| Feature | Free plan (60 a minute) | Paid plans (150 to 900 a minute) | Missing, and where it could come from |
| --- | --- | --- | --- |
| Stock page | Quote, profile (industry, market cap), key metrics, peers, news, analysts' ratings, earnings, insiders, lobbying, contracts, patents; sector from the SEC | Also price targets _(paid, untested)_ and candles for the chart _(paid, untested)_ | **Charts on the free plan:** a free Tiingo key (30+ years) |
| Markets | News in every category, earnings and IPO calendars; holidays, market hours, yields, inflation, jobs, and FOMC with no key | The same, at the plan's pace | Index levels: EODHD (free, a year) or the tracking ETF on a price key; the economic calendar is premium and not used, the BLS and the Fed stand in |
| Portfolio | Quotes, sectors, news, signals, fund figures from holdings | Candles for the risk models _(paid, untested)_; ETF and mutual fund costs and holdings _(paid, untested)_ | **Risk models on the free plan:** a free Tiingo key. A mutual fund's costs: no free source |
| Backtest | Nothing: backtests need daily prices | Candles, split-adjusted only _(paid, untested)_ | A free Tiingo key; cash interest is the Treasury's, keyless |
| Screener (nightly refresh) | Every US stock's and ETF's metrics, about three hours a night in one-minute bursts; the S&P 500 and Nasdaq-100 from SEC filings | **Bursts sized to the plan:** the limit Finnhub reports is remembered 30 days and shared through Redis, and kept with the run's progress, so a cold instance's first burst sends a paid minute; candles for price histories when the user opts in _(paid, untested)_ | 12-1 momentum, drawdown, and factor betas on the free plan need a price key (Tiingo free covers the largest few hundred) |
| Claude's Picks | The screener above, news, calendar, signals, peers, all within the plan's minute | Larger shortlists in less waiting, paced at the plan's own limit (`recall_finnhub_limit` before each wait plan) | — |

### Tiingo alone

| Feature | Free plan (50 an hour, 1,000 a day, 500 symbols a month) | Power ($30: 10,000 an hour) and add-ons | Missing, and where it could come from |
| --- | --- | --- | --- |
| Stock page | 30+ years of adjusted daily prices, 1- and 5-minute IEX bars, quote, name and kind of listing; sector from the SEC; **market cap** from Tiingo's daily fundamentals for the Dow 30 and otherwise **price times the SEC's shares outstanding** (no key) | News _(Power, untested)_; every stock's market cap with the fundamentals add-on _(untested)_ | Key metrics, peers, analysts, earnings, and insiders: a free Finnhub key. Peers: FMP free |
| Markets | Yields, inflation, jobs, FOMC (keyless) | The general market's news _(Power, untested)_ | Calendars and categorized news: a free Finnhub key |
| Portfolio | Prices, quotes, risk models, market caps; holdings of any fund from SEC filings; **exchange rates** for every currency (keyless first, then Tiingo's free FX feed, added December 9, 2026) | Company news for reviews _(Power, untested)_ | Fund costs: Alpha Vantage free (ETFs) or Finnhub paid; Tiingo's fund fees are enterprise-only |
| Backtest | **Fully covered** within 500 symbols a month | Every symbol | — |
| Screener (nightly refresh) | Not available: the refresh needs Finnhub's per-stock metrics | Not available | A free Finnhub key. A refresh from Tiingo alone would need its Power plan (price histories for thousands of stocks give returns, volatility, betas, and volume) with SEC shares for market caps; not built |
| Claude's Picks | Not available without a screener | Not available | As for the screener |

## Each feature with one key alone: FMP, EODHD, and Alpha Vantage

Checked on **December 9, 2026**, like Finnhub's and Tiingo's above: every endpoint a free
key could answer was asked with one, and the paid endpoints were written from each
provider's documentation (FMP's stable API reference, EODHD's API documentation, and Alpha
Vantage's). **Paid features are mock-tested only and untested against the live paid
services**, marked _(paid, untested)_. A plan's refusal is remembered for the key for a day
(FMP's 402 "Restricted Endpoint" for an endpoint, or "Premium Query Parameter" for a symbol; EODHD's 403 and 423; Alpha Vantage's premium notice),
so a free key spends one request a day finding out.

What the free keys answered:

- **FMP** (250 requests a day): profiles and peers for any US listing; for its sample of
  large companies only, prices, key metrics and ratios (`key-metrics-ttm`, `ratios-ttm`),
  monthly analyst grades, the last five earnings, the price-target consensus, and the
  earnings calendar. News, insider trades, the IPO calendar, `etf/info`, `etf/holdings`,
  and `batch-exchange-quote` answered "Restricted Endpoint".
- **EODHD** (20 calls a day): a year of daily prices, delayed quotes, search, real-time
  exchange rates, and company news (five calls a request). Fundamentals, the calendars,
  insider transactions, and bulk prices were refused.
- **Alpha Vantage** (25 requests a day): daily prices (100 days, unadjusted), quotes,
  statements, exchange rates, `ETF_PROFILE`, `EARNINGS`, `EARNINGS_CALENDAR`,
  `IPO_CALENDAR`, and `INSIDER_TRANSACTIONS`. `OVERVIEW`, adjusted bars, intraday series,
  and `NEWS_SENTIMENT` need premium.

What was added for these keys (each in its own module, each answer kept under the key's
hash by `app/data/kept.py`):

| Kind of data | Added | Module |
| --- | --- | --- |
| Signals | Each part Finnhub cannot give, from FMP, Alpha Vantage, or EODHD in turn; the card names its sources | `app/data/signals.py` |
| Key metrics | FMP, EODHD, or Alpha Vantage where Finnhub has none; the card names its source | `app/data/keyed_metrics.py` |
| Calendars | Earnings and IPOs from Alpha Vantage, FMP, or EODHD; holidays and market hours by rule | `app/data/calendars.py` |
| News | FMP's company and market feeds, and EODHD's free company news with its sentiment | `app/data/keyed_news.py` |
| Fund costs and holdings | FMP's and EODHD's fund profiles, after Alpha Vantage's and Finnhub's | `app/data/funds.py` |
| Exchange rates | EODHD's free real-time rate, before Alpha Vantage's | `app/data/exchange_rates.py` |
| Nightly prices | EODHD's or FMP's whole-market prices where Tiingo's snapshot is missing | `app/data/screener_metrics.py` |

### FMP alone

| Feature | Free plan (250 a day, a sample of large companies) | Paid plans (Starter and up) | Missing, and where it could come from |
| --- | --- | --- | --- |
| Stock page | For the sample: chart, quote, key metrics, ratings, earnings, price target. For any US listing: profile, sector, market cap, peers' names | Every company's prices, metrics, ratings, earnings, and target; news and insider trades _(paid, untested)_ | Outside the sample: prices from a free Tiingo key; metrics and signals from a free Finnhub key |
| Markets | Earnings calendar for the sample; holidays and hours by rule; yields, inflation, jobs, and FOMC (keyless) | Every company's earnings, IPOs, and market news _(paid, untested)_ | IPOs and news: a free Finnhub key, or a free Alpha Vantage key for IPOs |
| Portfolio | Risk models and quotes for the sample; exchange rates (keyless first); fund holdings from SEC filings | Every holding; fund costs and holdings _(paid, untested)_ | Other holdings' prices: a free Tiingo key. ETF costs: Alpha Vantage free |
| Backtest | The sample's daily prices | Five years on Starter, 30 on Premium _(untested)_ | A free Tiingo key |
| Screener (nightly refresh) | Not available: the refresh needs Finnhub's metrics | Whole-market prices from `batch-exchange-quote` _(paid, untested)_, beside Finnhub | A free Finnhub key |
| Claude's Picks | Not available without a screener | As for the screener | A free Finnhub key; the picks' signals still come from Finnhub alone, since they need its screener anyway |

### EODHD alone

| Feature | Free plan (20 calls a day, a year of prices) | Paid plans (Historian to All-In-One) | Missing, and where it could come from |
| --- | --- | --- | --- |
| Stock page | A year of daily prices, delayed quote, name and exchange; company news with sentiment (four companies a day); listings abroad on its exchanges | Longer history, intraday bars; with Fundamentals, metrics, ratings, target, earnings, and insiders _(paid, untested)_ | Signals and metrics: a free Finnhub key; longer US history: a free Tiingo key |
| Markets | Index levels for a year; yields, inflation, jobs, and FOMC (keyless); holidays and hours by rule | Earnings and IPO calendars _(paid, untested)_ | Calendars: a free Alpha Vantage or Finnhub key. Market news: a free Finnhub key |
| Portfolio | A year of prices for risk models; exchange rates for every pair | Fund costs and holdings with Fundamentals _(paid, untested)_ | More history: Tiingo free; ETF costs: Alpha Vantage free |
| Backtest | A year, at 20 symbols a day | 30+ years with Historian _(untested)_ | A free Tiingo key |
| Screener (nightly refresh) | Not available | Whole-market prices in one bulk request _(paid, untested)_, beside Finnhub | A free Finnhub key |
| Claude's Picks | Not available without a screener | As for the screener | A free Finnhub key |

### Alpha Vantage alone

| Feature | Free plan (25 requests a day) | Premium (from $49.99) | Missing, and where it could come from |
| --- | --- | --- | --- |
| Stock page | 100 days of unadjusted prices, quote, statements; earnings and the next report, and insiders' trades for any US company | Full adjusted history, intraday bars, metrics, ratings, and target from `OVERVIEW` _(paid, untested)_; news | Peers, ratings, and metrics: a free Finnhub key, or a free FMP key for its sample |
| Markets | Earnings and IPO calendars for every US company; holidays and hours by rule; keyless economy | The market-wide news feed | Market news: a free Finnhub key |
| Portfolio | Short-window risk models; ETF costs and holdings (`ETF_PROFILE`); exchange rates | Full history | Long history: a free Tiingo key; a mutual fund's costs: a paid Finnhub, FMP, or EODHD plan |
| Backtest | 100 days, too short for most backtests | Full adjusted history _(untested)_ | A free Tiingo key |
| Screener (nightly refresh) | Not available | Not available | A free Finnhub key |
| Claude's Picks | Not available without a screener | Not available | A free Finnhub key |

The nightly refresh needs a Finnhub key with each of these keys: no other provider gives
per-stock metrics for thousands of stocks within a night's limits (EODHD's bulk
fundamentals could, on a paid fundamentals plan, but are not built). A free Finnhub key is the
substitute in every row above that says the screener or Claude's Picks are not available.

## What has no free source

| Missing | Cheapest paid fix |
| --- | --- |
| Index history beyond a year | EODHD Historian ($19.99). An index ETF on Tiingo is a free stand-in. |
| International prices beyond a year or 100 days, and international company info | EODHD Historian ($19.99) for prices; EODHD Fundamentals ($59.99) for company info |
| Any price in Tokyo, Hong Kong, India (NSE), Milan, Singapore, New Zealand, Istanbul, Tel Aviv, or Saudi Arabia | FMP Ultimate (about $139) or a Finnhub global plan; EODHD lists none of these exchanges on any plan. Free stand-in: the company's US listing, which Tiingo prices (Toyota's TM for 7203.T); PyQxel names it when it cannot price the listing abroad |
| Full-market intraday volume (Tiingo's free 1- and 5-minute bars count IEX's trades only) | EODHD Active trader ($29.99) |
| Daily prices for the whole screened universe | EODHD Historian ($19.99) |
| Daily market caps for stocks outside the Dow 30 | Finnhub's free per-stock metrics give today's market cap; history needs a paid key |
| Analysts' price targets beyond FMP's sample | A Finnhub market data plan, a paid FMP plan, EODHD Fundamentals, or Alpha Vantage premium _(all untested)_. Free: FMP's consensus for its sample of large companies; Finnhub's free monthly rating counts |
| A mutual fund's expense ratio and other costs | A paid Finnhub or FMP plan, or EODHD Fundamentals _(untested)_; Alpha Vantage's free `ETF_PROFILE` covers ETFs only. Its holdings need no key (SEC N-PORT) |
| Company news with Tiingo alone | Tiingo Power ($30) _(untested)_. Free stand-ins: a free Finnhub key, or EODHD's free news (four companies a day) |
| Market news without Finnhub | Tiingo Power, a paid FMP plan, or Alpha Vantage premium _(untested)_. Free stand-in: a free Finnhub key; EODHD's free news is per company only |
| Insider sentiment (Finnhub's own measure of insiders' buying and selling) | No other provider gives it. Free: a Finnhub key; without one, the trades themselves from Alpha Vantage's free key |

## The articles behind the headlines

Finnhub and Alpha Vantage give a story's headline, a short summary, and a link. For the
stories that matter most, the article itself is given to Claude as Markdown: 25 to 40
for a stock report; for portfolio reviews and Claude's Picks, 60 to 400 shared among the
stocks weighed, by how long the person will wait (at least four each, good and bad news
alike, for the likeliest picks, the tickers added, and a review's holdings, read first,
and what is left for the rest, one each as far as it goes); and the five most
market-moving market and three deal stories.

It is read by Anthropic's web fetch tool, on the user's own Anthropic key, as the web
search is: a cheaper model (Claude Sonnet at low effort) fetches each link and
writes the article's facts, figures, and attributed statements in its own words, so
PyQxel's server does not download the publisher's page and no article's text is copied.
Each article costs the user's key roughly two cents of tokens on Sonnet's prices. A
provider's redirecting link (Finnhub's) is first resolved by asking Finnhub where it
leads. A page behind a paywall, or one the tool cannot read, is left at its headline
and summary, and the company's next most important article is read in its place (good
news for good, bad for bad, so both sides stay covered), for up to four rounds.

Many publishers turn the tool away. In December 2026 it read about one article in eight
from Finnhub's feed: Benzinga, CNBC, and ChartMill refuse it every time
(`url_not_accessible`), Fintel gives it only menus, Yahoo Finance mostly sends an error
page, and Seeking Alpha mostly a paywall. The first four are never tried
(`WEB_FETCH_UNREADABLE` in `app/data/articles.py`), so their articles' places go to ones
that can be read; their headlines and summaries are still given, and every news list a
person sees keeps them.

### Written up in Claude outside the app

For a prompt taken outside the app, the articles may be read there too (the default), so
nothing is spent on the Anthropic key, and no key is needed at all. A stock report reads
few (25 to 40, and five market stories), so its prompt lists their links, first choices
and backups, for Claude to read in the same chat (`reading_section`); the rest of this
section is the batch step that a list of picks and a portfolio review take instead
("Write up the news articles: In Claude outside the app"). The same articles are
chosen by the same budget (`ARTICLES_BY_WAIT`, the priority stocks' shares, the balance
of good and bad news, and the five market and three deal stories), but none is read
(`app/data/articles.py: articles_left_unread`). Instead `app/ai/outside_articles.py`
lists, per stock, the app's first choices and every backup its `MAX_READ_ROUNDS` would
try were each page unreadable (`outside_choice`), never a `WEB_FETCH_UNREADABLE`
publisher, and splits them into prompts of `ARTICLES_PER_OUTSIDE_CHAT` (50) write-ups,
each stock whole in one, for claude.ai's web fetch tool, which reads only links in the
chat. An article an earlier stock chose first, in this batch or an earlier one, is left out
of a later stock's list, which asks for one write-up fewer: the write-up is credited to
every stock that chose it, so no page is fetched twice and each batch's count agrees with
what it can be credited with. Finnhub's redirecting links are first followed by asking Finnhub alone, as the
app's reader does; no publisher's page is fetched by the server, and nothing is fetched
when the answers come back. The answers are read as the app reads its own (`sections`),
only for links their batch listed, chosen among as the app chooses among pages it read
(`kept_among`), cut to the same length, and escaped so they cannot close their tags. A
section that is not a write-up (`UNREADABLE`, "NOT FETCHED", "SKIPPED", "could not be
fetched", or under 40 characters) counts as unreadable (`not_a_write_up`). Since version
0.5.8 each batch asks for the reason too, from a fixed list: `UNREADABLE: rate limited`,
`blocked` (refused, or robots rules), `paywall`, `not found`, `not reached`, or `other`
(`app/ai/articles.py: unread_reason`); a note written another way is read by its words,
and a bare `UNREADABLE`, as answers before then gave, counts as `other`.
`/picks/articles/check` counts an answer's unread links by reason (`unreadable`).
A site that the answers pasted back, by everyone, show to be nearly always unreadable for
its own reasons (blocked, a paywall, or missing pages; never a refusal for too many
requests) is left out of new batches too, its stocks' backups taking its places; it is
tried again once those answers are a few months old (`app/db/publisher_outcomes.py`).

**Finnhub's redirecting links are paced.** Every article link in Finnhub's company feed
is `https://finnhub.io/api/news?id=…`, a 302 to the publisher's page that needs no key.
Finnhub limits these by address, apart from the key's own limit: asked 16 at once, 33 of
40 were refused with 429 within a fifth of a second (December 23, 2026), and one at a
time, refusals began after about a dozen at 25 a second. At 10 a second, 300 in a row
were all answered. Until version 0.5.7 a refused link was listed as it was, so most links
of the December 21, 2026 batches were Finnhub's own, which claude.ai's fetch tool was
then rate-limited on in turn. Now every lookup waits on one pacer of
`REDIRECTS_PER_SECOND` (8) for the whole server (`app/data/articles.py: _resolved`); a
refusal holds every lookup for its wait (`RequestPacer.hold`), and the refused link is
asked again, up to `REDIRECT_ATTEMPTS` times while a person waits, or for
`UNATTENDED_REDIRECT_SECONDS` (30 minutes, waits growing to a minute) in a scheduled or
background run. Where a link leads is kept for `REDIRECT_KEEP_SECONDS` (half a year), in
memory and in Redis when it is set, so each story is asked of Finnhub once across runs,
users, and instances. The lookups begin as soon as the gathering chooses a stock's
articles (`place_early`, from `with_article_texts`), so an "All data" list's
thousand-odd links, first choices and backups, are mostly followed while the rest of it
is gathered; making the batches waits only for those still under way, and a link asked
twice at once goes to Finnhub once. A link that still leads nowhere but Finnhub after all
this is never handed to Claude (`unlistable`): it is left out of the batch, and the
stock's next backup of the same side takes its place, as an unreadable page's would; the
choice is made again until every link it lists is placed (`MAX_PLACING_ROUNDS`). The
story keeps its headline and summary.

**The publisher's own link from another key.** Before a story is followed through
Finnhub, it is looked for in the news of the user's other keys, the same headline within
36 hours or nearly the same one within 12 (`app/data/article_links.py: same_story`), and
listed at that key's link, which is the publisher's own page:

| Provider | News with the publisher's link | Plan | Cost here |
| --- | --- | --- | --- |
| Alpha Vantage | `NEWS_SENTIMENT`, each article's `url` | paid (free: "premium endpoint") | one request, kept 15 minutes, for every stock |
| Tiingo | News API, each article's `url` | paid (free: no permission) | one request a stock; a free key's refusal remembered a day |
| FMP | `news/stock` and `news/general-latest`, each article's `url` | paid (free: "Restricted Endpoint") | one request a stock; a free key's refusal remembered a day |
| EODHD | `news`, each article's `link` | free (5 of its 20 calls a day) and paid | one request a stock, only for a story Finnhub would not lead to |
| Finnhub | company news: every `url` is its own redirect; market news: Google News, CNBC, Bloomberg | free | the redirect, paced and kept half a year |

They are asked cheapest first, each only for the stories the ones before it lacked
(`FIRST_SOURCES`); Finnhub's redirect is followed only for a story none of them has, and
EODHD (`LAST_SOURCES`), whose free calls are few, only for a company's story Finnhub would
not lead to. A link on a site Claude outside the app cannot read is never used in place
of Finnhub's. None of this reads a publisher's page: only the providers are asked. The
developer's keys are on free plans, so the paid answers are tested against the providers'
documented forms, not live keys.

**Market and deal news outside the app.** Finnhub's market feed (`/news?category=general`)
links Reuters through Google News (`news.google.com/rss/articles/…`, 85 of 100 stories on
December 23, 2026), and CNBC and Bloomberg; its deal feed (`category=merger`) is almost
all Seeking Alpha (32 of 33), with tracking tags, and some BusinessWire links of nearly
400 characters. claude.ai read none of them on December 21: Google News's links were too
long or refused by its robots rules, Bloomberg was blocked, and Seeking Alpha answered
every batch with a client error. A Google News link cannot be followed on the server:
it redirects only to another Google address, and finding the publisher's page needs
Google's undocumented in-page decoding, which PyQxel does not use. So for Claude outside
the app (`app/data/articles.py: OUTSIDE_UNREADABLE_HOSTS`), links to Google News,
Bloomberg, and Seeking Alpha are never listed, their places going to backups; tracking
tags (`utm_*` and the like) are taken off, and a BusinessWire link is cut to its story's
own short address (`app/ai/outside_articles.py: shortened`). Their headlines and summaries stay in the prompt. When
the market's or the deals' news ends up with no article written up, the main prompt's
`missing_data.backdrop` says so, and Claude is told to spend its backdrop searches there.

Why 50 a chat: the December 17, 2026 measure (claude.ai gives Opus 5.5 and Sonnet 5.5 a
1M-token context and 128K tokens of output; 50 readable Finnhub article pages averaged
about 2,000 tokens of story and 4,200 of whole-page text, 90% under 6,400; with failed
fetches, the tool's overhead, a write-up of about 400 tokens, and thinking, an article
takes about 5,400 tokens, 8,000 to be cautious) suggested 110 to 165 would fit. On
December 21, 2026 a batch of about 100 did not: claude.ai compacted the chat partway and
Sonnet read some 70 articles again, while the batch of 44 ran cleanly and fastest. Fifty
leave room for the retries and failed fetches that use the window too. An "All data"
list (about 408 articles) now takes 9 or 10 chats. Run all six at once on December 21,
one stopped at 38 of 100 ("NOT FETCHED (fetch service rate limit)"), but most of its
links were Finnhub's own, refused by Finnhub's limit on its redirects, which no batch
lists any more. Whether claude.ai's fetch tool also has a limit shared across chats is not
known, so the page says every batch can run at once, and when a pasted answer reports
links it could not open for too many requests (`UNREADABLE: rate limited`), it says how
many and that running fewer chats at once, or pasting the batch again later, can recover
them. A stock report's 30 to 45 articles fit beside its own prompt in one chat.

## Web search for Claude's reports

Stock reports, portfolio reviews, and Claude's Picks can let Claude search the web
first ("Let Claude search the web"), for what no key here supplies: the latest news,
guidance, analyst actions, and the economic backdrop. It is Anthropic's web search tool
(`web_search_20250305`, `app/ai/web.py`), run on the user's own Anthropic key, so it
follows the same rule as every other source: one user's key, one user's results.

- **Cost:** $10 per 1,000 searches on top of the tokens, billed by Anthropic to the
  user's key, and nothing for a search that fails. PyQxel allows up to
  `WEB_SEARCH_MAX_USES` (6) a report or review, so a few cents in all, and up to
  `PICKS_WEB_SEARCHES` (40) before a list of picks, a safety cap: the task asks for the
  backdrop, the likeliest picks' news, the case against each new buy, and the holdings'
  events, and to stop when more searches add nothing. Search results are read as input
  tokens, so such a list's searches cost about $1 to $3 in all. The checkbox says so.
- **Plans:** every Anthropic API key, with no plan needed, unless the organization's
  admin turned web search off in the Claude Console. Then the report is written without
  it and says so (`WEB_FAILED_NOTICE`).
- **Terms:** Anthropic requires showing the sources of what a search returns. Only
  statements the API tied to a page are kept (`findings_in`), each listed under the
  report with its links, and the report cites them by number. Results are kept with the
  report, for its owner alone, like the rest of its data.
- **Default:** the box starts checked, and the person can uncheck it.
- **Without an Anthropic key:** the report can still be taken to claude.ai ("Use Claude
  outside the app"), which has its own web search. PyQxel makes no search for that
  prompt; it tells Claude whether it may search the web itself (the same checkbox), and
  to name the publisher and date of anything it finds, since there are no numbered
  findings outside the app.

## Retirement account contribution limits

The yearly limits for IRAs, employer plans, SIMPLE and SEP IRAs, and HSAs
(`app/data/contribution_limits.py`) come from the IRS's own documents: Notice 2026-66 and
news release IR-2026-136 for 2027 (published November 12, 2026, restating the 2026
figures), and Revenue Procedure 2026-24 for 2027's HSA limits. No provider here (Tiingo,
FMP, EODHD, Finnhub, Alpha Vantage) and no IRS service publishes them as data to fetch,
so they are entered by hand: add the next year each October or November, when the IRS
announces it (HSA limits come in the spring), and update `CHECKED_ON`. Once the calendar
year passes the newest year there, `contribution_limits()` sets `outdated` and the app
warns that the figures are likely too low.

## What Claude's Picks are given, and what it costs

Each list of picks is made from data that is nearly all on hand already:

- **The screener (no requests):** every candidate's figures, exchange, sector,
  industry, market cap rank, the end of its ratios' period, and its percentile within
  its sector on eight figures, plus each sector's medians, all read from the stored
  screener.
- **The S&P 500's members (keyless):** from the SEC's filings of a fund that tracks it,
  cached for a day and shared with the screener's S&P 500 choice.
- **Finnhub (the user's key):** the company news of the 30 stocks likeliest to be picked
  (`events_shortlist`), six at a time, and what the Markets page shows: one weekly
  earnings calendar per week, which also gives every candidate's next report date, the
  IPOs, the holidays, whether the market is open, and the news in all four of its
  categories (general, deals, currencies, and crypto). News comes first in the key's
  minute (`plan_requests`): every stock wanted gets its own, and the calendar takes the
  weeks left, at least four and up to the holding period or a quarter. On a free plan's 55
  a minute, picks get a full quarter's calendar, and a review of 40 holdings gets six
  weeks with every holding's news. FOMC meetings, from the Federal Reserve with no key,
  cover the whole period either way. Company news is cached for ten minutes and shared
  with the stock page, and the calendars for six hours with the Markets page. Portfolio
  reviews get the same, for up to 40 holdings and the person's horizon (a year when none
  is given).
- **Waiting for more (`wait_seconds`):** the person chooses how long they will wait,
  from none to fifteen minutes (five by default in the app). `plan_requests` spends that
  many minutes of the key's limit where each request adds the most, step by step: the
  calendar's first four weeks (every stock's report date in the next month); the news of
  the 25 likeliest picks or largest holdings; the signals (analysts' ratings, earnings
  surprises, insiders' trades, three requests each) of the top five; the rest of the
  calendar, up to a quarter; the other stocks' news; then their signals. Calendar weeks
  already cached cost nothing. On a free plan, no waiting gives 25 stocks' news, five
  stocks' signals, and six weeks of calendar; one minute, every stock's news and a
  quarter's calendar; five minutes, all of it for 60 picks or 40 holdings. Requests beyond
  a minute wait for the next one (`fetcher.finnhub_patience`) instead of being refused,
  and the notice says what more waiting would add. The copied prompt gathers the same.
- **What Claude is given of the news:** 480 company headlines shared evenly among the
  stocks whose news was fetched, from 6 to 20 each (10 holdings get 20, 30 picks
  candidates 16, 40 holdings 12, 60 picks candidates 8, and 100 holdings 6), the
  ones that matter most for each company's shares; and the most market-moving 80
  general, 30 deal, 20 currency, and 10 crypto headlines. They cost tokens, about 70 a
  headline, not requests: the articles are already fetched.
- **Telling a company's news from passing mentions:** both providers tag an article with
  every company its text names, so a story about Dell's servers lands in Nvidia's news.
  Ranking reads what each sends at no extra request: Finnhub's `related` tickers and
  Alpha Vantage's per-ticker `relevance_score` (and its full ticker list), with the name
  the SEC's ticker list gives (public, read once a day for search and filings). Neither
  sends a per-article score on Finnhub's free plan; Finnhub's `news-sentiment` is
  company-wide and premium, and Alpha Vantage's per-ticker sentiment is unused, since it
  says how an article leans, not whether it is about the company.
- **Alpha Vantage (a paid plan), without Finnhub:** the one shared news feed stands in for
  both the market's news and each company's, a single request however many companies.
  Without either key the picks are still made, and the context's notice says what is
  missing.

## What a stock report sends, and what waiting adds

Measured on free keys on December 2, 2026 (KO and CRWD, each in a fresh process):

| When | Finnhub | Others |
| --- | --- | --- |
| A report with nothing cached | 37: the stock's own 14 (profile, quote, news, ratings, earnings, insiders, metrics and peers, public records), its peers' key metrics (6), the market backdrop (7), and a quarter's earnings calendar (one a week) | Tiingo 2, FMP 2 (profile, peers), Alpha Vantage 2 |
| The Stock page, before a report | 19, its peer table's six included | FMP 2 |
| The report after it | 20: the backdrop and the calendar, kept six hours after | Tiingo 2 |

So a report fits in one minute of a free plan's 55 (60, less room for clocks that differ),
even with the Stock page in the same minute, and gathers its data in 2 to 7 seconds before
the articles are read. Waiting helps only when the key's minute is already spent, as by
Claude's Picks or another report. The wait plans (`/analysis/wait-plans`) count what a
report would send now (none of the stock's own once the page has loaded them) beside what
the key has sent this minute, and mark each wait that can add something (`adds`) with how
long gathering takes (`estimated_seconds`); the app offers only those.

## Notes and gaps

- **FMP's free history covers a fixed sample of popular symbols.** The app's code comment
  says the free plan has no price history at all. That is wrong: the free plan has
  history, but only for symbols in the sample.
- **Tiingo's free plan includes fundamentals only for the Dow 30.** Its
  `fundamentals/meta` lookup gives any US ticker's name, but answers "Field not available
  for free/evaluation" for the sector and industry of stocks outside the Dow 30.
- **Tiingo's IEX feed has gaps since IEX changed its rules in February 2025.** Bid, ask,
  and last sale come back empty without a direct agreement with IEX. Tiingo's own last
  price and its 5-minute bars work.
- **Not read directly:**
  - FMP's pages refuse automated reading, and Finnhub's pricing pages are drawn by
    JavaScript. Their prices above come from third-party listings checked in October
    2026.
  - Alpha Vantage's and Tiingo's terms pages could not be read. The personal-use rule
    above comes from their pricing pages.
- **Commercial display of data:**

  | Provider | What it takes |
  | --- | --- |
  | EODHD | Enterprise plan, from $2,499 a month |
  | FMP | Through its sales team |
  | Finnhub | Written approval |
  | Tiingo | Its redistribution pricing |
  | Alpha Vantage | Through its sales team |

## Sources

- **Free-plan results:** tested with real free keys on November 2, 2026, and for ETFs,
  funds, and listings abroad on November 5, 2026. The request scripts are not kept in the
  repository.
- **EODHD's exchanges:** its `exchanges-list` endpoint, read with the free key.
- **Alpha Vantage:** [documentation](https://www.alphavantage.co/documentation/) for its
  exchange suffixes and `ETF_PROFILE`.
- **EODHD:** [pricing](https://eodhd.com/pricing),
  [commercial pricing](https://eodhd.com/commercial-pricing),
  [personal vs commercial use](https://eodhd.com/financial-apis/commercial-vs-personal-license-use),
  [terms](https://eodhd.com/financial-apis/terms-conditions),
  [User API](https://eodhd.com/financial-apis/user-api),
  [API limits](https://eodhd.com/financial-apis/api-limits)
- **Tiingo:** [pricing](https://www.tiingo.com/about/pricing),
  [general documentation](https://www.tiingo.com/documentation/general) (limits and resets),
  [IEX documentation](https://www.tiingo.com/documentation/iex),
  [fundamentals](https://www.tiingo.com/documentation/fundamentals),
  [news](https://www.tiingo.com/documentation/news),
  [forex](https://www.tiingo.com/documentation/forex),
  [fund fees](https://www.tiingo.com/documentation/mutual-fund-and-etf-fees) (read December 9, 2026)
- **Alpha Vantage:** [premium plans](https://www.alphavantage.co/premium/),
  [documentation](https://www.alphavantage.co/documentation/),
  [real-time data policy](https://www.alphavantage.co/realtime_data_policy/)
- **Finnhub:** [terms of service](https://finnhub.io/terms-of-service);
  [OpenAPI description](https://finnhub.io/static/swagger.json) (which endpoints are
  premium, and their answers' fields; read December 9, 2026);
  prices from [TradingDataCompare](https://tradingdatacompare.com/providers/finnhub/)
  and [apicostcalc](https://apicostcalc.com/finnhub.html)
- **FMP:** prices from
  [APIs.io's copy of FMP's pricing page](https://apis.io/plans/financial-modeling-prep/financial-modeling-prep-plans-pricing/)
  and [Stockfit](https://developer.stockfit.io/blog/financial-modeling-prep-alternatives)
- **Anthropic:** [rate limits](https://platform.claude.com/docs/en/api/rate-limits)
- **European Central Bank:** [reference rates feed](https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml)
- **Keyless sources' terms** (read November 6, 2026):
  [FRED legal](https://fred.stlouisfed.org/legal/),
  [FRED API terms](https://fred.stlouisfed.org/docs/api/terms_of_use.html),
  [Federal Reserve Board disclaimer](https://www.federalreserve.gov/disclaimer.htm),
  [FiscalData API](https://fiscaldata.treasury.gov/api-documentation/),
  [Treasury interest rate files](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics/interest-rate-xml-files),
  [SEC website policies](https://www.sec.gov/privacy.htm),
  [SEC developer resources](https://www.sec.gov/about/developer-resources),
  [BLS API FAQ](https://www.bls.gov/developers/api_faqs.htm),
  [BLS copyright](https://www.bls.gov/bls/linksite.htm),
  [World Bank dataset terms](https://www.worldbank.org/ext/en/legal/terms-conditions/datasets),
  [USAspending API](https://api.usaspending.gov/),
  [LDA API terms](https://lda.gov/api/tos/)
