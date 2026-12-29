# Features and Models

How each part of PyQxel works, and what Claude is given. For a tour of the pages, start with
[Getting started](getting-started.md).

* [Stock pages](#stock-pages) · [Markets](#markets) · [Stock screener](#stock-screener) ·
  [Claude's Picks](#claudes-picks) · [Portfolio](#portfolio) · [Backtesting](#backtesting)
* [What Claude is given](#what-claude-is-given), and [Claude outside the app](#claude-outside-the-app)

Every route, with its options, is in the API's interactive docs at `/docs`. Returns and
volatilities are decimals (0.25 = 25%).

## Stock pages

Four tabs: **Overview** (price, key metrics or a fund's holdings, and peers), **Risk** (factor
exposures and volatility), **News and Signals** (news, analysts, earnings, insiders, and
public records), and **AI Report**.

* **Price and volatility**: daily and intraday bars, a GARCH(1,1) volatility forecast fitted on five years of returns (with the `arch` package), and an EWMA estimate beside it.
* **Factor exposures**: a regression of the stock's excess returns on the Fama-French factors (three-factor, Carhart four-factor, or five-factor), with Newey-West t-statistics, alpha, and each factor's share of the risk. Where Ken French's data is not used, the market factor is estimated from SPY, and the others roughly from ETFs.
* **Funds**: an ETF's or mutual fund's costs, holdings (from its SEC N-PORT filings), asset mix, and the figures weighted from the companies it holds.

### Fundamentals and valuation

Financial statements come from the company's XBRL filings on SEC EDGAR (US GAAP or IFRS, foreign issuers in their own currency), with Finnhub's and Alpha Vantage's relays filling gaps: trailing-twelve-month revenue, profits, cash flow, and EBITDA, each with growth and five years of history, and the balance sheet. With the market cap they give P/E, P/S, EV/EBITDA, free cash flow yield, margins, and return on equity. A ratio that means nothing (EV/EBITDA for a bank) is left out and says why.

### Company news

Two weeks of a company's news from Finnhub (or Alpha Vantage's paid feed), with counts by day and publisher; copies of a syndicated story count once.

### Analysts, earnings, and insiders

From Finnhub: analysts' ratings by month, earnings surprises and the next report date, insiders' open-market trades and sentiment, key metrics and peers, and public records (federal lobbying, government contracts, patents, recent SEC filings). Revenue growth and price to free cash flow for banks come from the filings, since Finnhub's are wrong for them.

Peers: the stock beside six competitors, those Finnhub and FMP list and the screener's stocks of the same industry nearest in market cap, with valuation, growth, margins, return on equity, recent returns, volatility, and beta. Figures come from the user's screener where it has a company, else from Finnhub's key metrics. Reports are given the same table.

### AI stock reports

An investment thesis or a risk summary, written by Claude from all of the above, plus the market backdrop, the stock's screener figures and sector ranks, its sector's medians, its recent 8-Ks, the Risk Factors and MD&A sections of its latest 10-K and 10-Q, 60 headlines, and the 20 most important articles in full ([what Claude is given](#what-claude-is-given)). Reports stream as Claude writes, are stored, and are reused for a day unless asked anew.

## Markets

FOMC meetings (from the Federal Reserve, no key), market holidays, earnings reports of large companies, IPOs, and market news by category, with the Treasury yield curve and the BLS's inflation and jobs figures behind every AI report.

## Stock screener

The screener filters and ranks a stored universe of US stocks on valuation, growth, margins, returns, momentum, volatility, drawdown, and factor betas, by sector and index, so a screen answers at once. A shared universe is built each weekday from the SEC's data and a licensed FMP key (`python -m app.jobs.screener`).

### Each user's own screener

Free data plans are for personal use, so a user can build a universe of their own on their own keys: on the Screener's Refresh Schedule tab, they choose what it rebuilds (every US stock, every US ETF, Nasdaq, the S&P 500, the Nasdaq-100, international stocks, and up to 100 tickers of their own) and when, and the nightly job (`python -m app.jobs.nightly`) refreshes it. Their market data keys are stored encrypted for it, and deleted when it is turned off. It costs its server time, [paid at cost](accounts-and-billing.md#paying-for-the-nightly-refresh).

## Claude's Picks

Claude picks five to ten securities to buy now and hold for a period from a week to sixty years, from the screener's leaders on each measure, with the profile you give (risk tolerance, amount, kinds of security, notes, holdings to consider). Its page has two tabs: **Your Picks** (the latest or an earlier list, how it has done, and every saved list) and **Make New Picks** (the form, in four parts, and the schedule). The Screener and Portfolio link to it.

* **Each pick** has its weight, conviction, thesis, main risk, and an order to place: market, limit, or stop-limit, how long to leave it open, what to do if it never fills, and an optional stop-loss and profit target. A limit or stop-limit order may name a backup: another candidate to buy with the same money, at market, if the pick opens at or above a set price before its order fills, or the order ends unfilled. Claude gives one for each such pick when the holding period is three months or less, so a jump neither leaves the money idle nor chases the price. The page writes them as steps for a Fidelity account, all in the regular session (9:30 a.m. to 4 p.m. Eastern), since Fidelity does not yet offer the overnight session Nasdaq and NYSE Arca opened on December 6, 2026: whole shares take the order as given, and the fraction left over is bought in dollars with an order of the same kind, a market order or a day limit entered each morning, since Fidelity takes fractional orders only as those, and no stop or conditional orders (OCO, OTO).
* **Performance** replays each list's orders on daily bars, the regular session's, closing at the 4 p.m. official close: a pick counts as bought only if and when its order would have filled, at that price, and one that never fills counts as cash, earning nothing (unless it has a backup, which is then counted from the open it would have been bought at), as does money a stop-loss or profit target sells out of. In a rebuild, a buy is counted only once its money exists: any part a later sale pays for counts from the open on the day that sale filled. The page's steps avoid that wait: the server makes every limit sale whose money the buys need a market sale, placed at the open before the buys. In a rebuild, money already in holdings counts from the last close before the list, whether Claude kept the holding or sold it (a sale adds the holding's move up to its fill), so a weekend's or a night's move is counted, and no choice of what to keep can profit from a move already seen. The benchmark's money goes in at the same moments: from that close for the held share, and at the first fill a market order would get for the rest. A choice shows a rebuild either way: the whole portfolio (the default, as above) or Claude's picks only, the sold holdings left out; the list's notice and its Sales added figure give the difference. Lists are measured against SPY, QQQ, DIA, IWM, or VTI until their period ends.
* **Rebuilding a portfolio**: with the holdings of chosen portfolios shown, Claude can turn them into its picks. The whole value, the holdings priced (the screener's price, else a quote, in dollars), money-market funds such as SPAXX, and the cash to trade, is reallocated: holdings worth keeping stay among the picks, and every other one gets a sell or trim order, market or limit, listed first, since the sales pay for the buys. Orders are sized from that value and shown in dollars or percentages.
* **Several accounts**: with two or more portfolios shown, the plan can be made for each account apart, since money cannot move between them. A rebuild takes each account's cash (`cash_by_portfolio`) and reshapes each account's holdings within it; new money can be split by account (`amount_by_portfolio`), or kept as one combined amount and list. Claude places each pick in one or more accounts (`allocations`) and each sell in the account that holds it, putting tax-inefficient holdings where they are taxed least and judging each sale's tax by its account. The server drops unknown accounts, moves a sell named in the wrong account, and scales back an account planned for more than its money; when the split cannot be used, the page shows one combined plan and says so. Orders are listed by account, sells first, sized from that account's money. Weights still describe the whole, so performance is measured the same way.
* **Taxes on sales**: each portfolio shown counts as taxed or untaxed by its account type (set on the Portfolio page), and any of them can be marked untaxed for one list alone (`untaxed_portfolios`). Claude swaps freely where sales owe no tax, and keeps a holding in a taxable account only when the tax on selling it would outweigh the gain. With no portfolio shown, one box says the new money goes into an untaxed account.
* **Keeping picks past the period**: picks are still chosen for the holding period, but Claude may say to hold some longer, or until a condition is met; for recurring picks it writes a handoff for the next list. "Use in my next picks" adds it to the next picks' additional context as a block labeled with the list's date (an older handoff block is replaced, the rest of the box kept), and clicking again takes only that block back out; Claude is told the labeled block is its own earlier list's note and the rest is the person's.
* **Scheduled picks** are made weekly or monthly while the browser is closed, on the stored keys.

## Portfolio

Up to five portfolios of up to 40 holdings, each with its account type and contribution
room, in three tabs: **Holdings**, **Risk** (the simulation and co-movement below), and **AI
Review**.

* **Monte Carlo simulation**: outcomes over a horizon, with copula or historical dependence and empirical or Student t returns, and VaR, CVaR, drawdowns, and a fan chart.
* **Copulas**: Gaussian and Student t fits of how holdings move together, with each pair's tail dependence and how often they actually had their worst days together.
* **AI review**: Claude reviews concentration, risk contributions, and diversification, given each holding's screener figures, news, filings, and signals, the market backdrop, and your latest picks, and sets a target for every holding; the server turns the targets into exact orders at the latest prices. Several portfolios can be reviewed as one, or each with its own plan.

## Backtesting

Built-in strategies (moving average crossover, time-series and dual momentum, mean reversion, RSI, Bollinger Bands, Donchian breakouts, volatility targeting, MACD) on one or two symbols against buy-and-hold, with costs, cash interest from Treasury bills, and factor attribution. *Across tickers* ranks 3 to 60 symbols by momentum, trend, reversal, or low volatility and holds the best. Custom strategies in Python (Pyodide) or C++ (Clang to WebAssembly) run in the browser, and only their positions reach the server. A coding assistant, on Claude Sonnet 5.5, explains and rewrites the code.

## What Claude is given

* **Documents as Markdown**: SEC filing sections keep their tables as Markdown tables.
* **Full articles**: the stories that matter most come with the article itself, as Markdown: read by Anthropic's web fetch tool on your Anthropic key, where Claude Sonnet writes up each article's facts in its own words (about two cents an article). Every headline is still given, and the full articles outweigh them.
* **Brief article summaries**: an option for picks and reviews. The same articles are read, but Claude Sonnet writes each up in about 160 words (the facts that matter most) instead of about 650, so hundreds of articles fit in the prompt without any being left out.
* **Waiting for more data**: a free Finnhub plan answers 60 requests a minute, so a longer wait gathers more. Reviews and picks spend the wait in priority order (for picks, your added tickers and the 25 likeliest picks in the order you choose, then your held stocks, then the rest; for reviews, your holdings, then your latest picks), and full articles are shared out the same way, 40 to 120 in all. The "i" beside *Wait for more data* shows what each wait gathers.
* **Additional context**: a box on every AI report for articles, research, or a picks handoff to weigh, kept apart from the notes, which say what to tailor to.
* **Web search**: optional; Anthropic's web search tool on your key, with every finding tied to its source.
* **Within what Claude reads at once**: Claude reads at most 1,000,000 tokens a request, its answer included. When picks or a review gather more than fits, the prompt is counted with Anthropic's token counting on your key (free), and only as much as must go is left out, least likely first: article texts, then whole news, then table rows. The prompt says what was left out. A prompt taken outside the app keeps room for claude.ai's own instructions, and its size is the counted one (estimated without a key).
* **Model and effort**: every report records the model and effort that wrote it. Times are given to Claude in UTC and shown, and written by Claude, in Eastern Time.

### Claude outside the app

Every AI report can instead hand over its exact prompt, with all the same data, to paste into Claude yourself (on claude.ai, for instance), with no API cost. Paste Claude's answer back and it is checked and saved like any other, marked as written outside the app, with the model Claude names and the effort you note. The app suggests Sonnet at High effort for the first pass and the article batches, and Opus at High effort for everything else, and turning Claude's memory off in each new chat (under the + button), so that Claude relies on the prompt alone.

The news articles can be read outside the app too, so getting a prompt spends nothing on your Anthropic key (on the key, about two cents an article: under $1 for a stock report, up to about $8 for a list of picks or a review with "All data"). This is the default. A stock report's prompt then lists the links of the articles the app would have read, with backups, at its end, and Claude reads them in the same chat before it writes. For Claude's Picks and portfolio reviews, which read up to about 400, the prompt is gathered as usual and the same articles chosen, but none is read: the app gives one prompt per batch of 50 articles instead (9 or 10 for "All data"), each to paste into its own chat on claude.ai, whose web fetch tool reads the pages; they can all run at once. If an answer reports links that were not opened because too many pages were asked for at once, the page says how many, and that running fewer chats at the same time, or pasting the batch again later, can recover them. Each batch lists every stock's links in order of importance, each with its publisher and whether it reads as good or bad news, how many write-ups the stock needs, and backups of the same side for pages that cannot be read. Each answer pasted back is counted against what its batch asked, and the main prompt is then built with the write-ups, laid out exactly as in the app. A batch left out keeps its stocks' headlines, and a list made this way records that nothing of it was on your key. A prompt built in the background works the same way, its articles written up once it is ready.
