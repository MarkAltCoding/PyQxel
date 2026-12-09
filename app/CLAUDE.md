# The API (`app/`)

FastAPI, async throughout. A request runs **endpoint → `data/` fetch → `stats/` compute →
`models/` schema**. Endpoints hold no math, and `stats/` makes no network calls.

## How a request flows

- **Auth:** every `/api/v1` route takes `user: CurrentUser` (`api/auth.py`), from the
  `Authorization: Bearer <key>` header, rate-limited per user. Provider keys come per
  request (`core/credentials.py`: `current_provider_keys()`), never from the database.
  The one exception is the nightly refresh of a user's own screener (`jobs/nightly.py`),
  which runs with no request: users who opt in have their market data keys stored,
  Fernet-encrypted under `CREDENTIALS_ENCRYPTION_KEY` (`core/security.py`), in
  `nightly_refreshes`, deleted on opt-out or account deletion (`db/nightly.py`). Scheduled
  Claude's Picks (`db/scheduled_picks.py`, `/me/picks-schedule`) store the Anthropic key
  too, the same way, in `scheduled_picks`; the same job makes them (`jobs/nightly.py:
  run_scheduled_picks`), never while the user's own refresh runs, and
  `/me/schedule-conflicts` warns of overlaps before either is saved. The refresh's days
  and per-weekday times are a `RefreshSchedule` (`models/schedule.py`, `stats/schedule.py`,
  with the NYSE's holidays by rule).
- **Market data:** `data/fetcher.py`. `fetch_price_history`, `fetch_ticker_info`, and
  quotes try `available_providers(kind, symbol)`: the user's keys in the order
  `PROVIDER_ORDER` sets for each kind of data (daily, intraday, quote, profile, exchange
  rate) and kind of symbol (US, index, abroad), cheapest first as `docs/data-sources.md`
  explains, leaving out a provider that does not list a symbol's exchange abroad
  (`provider_covers`; `eodhd_symbol` and `alpha_vantage_symbol` translate the suffix),
  through `first_success()`. An index's daily history longer than any key gives comes from
  the ETF that tracks it (`INDEX_STAND_INS`: SPY for ^GSPC), with a notice. A plan's
  refusal or reached limit is remembered per key and passes the request on; a free plan's
  partial history (a `HISTORY_NOTICE`) is kept only if no later key does better. When every
  key refuses, `plan_hint` names the keys that could answer and, for a listing abroad, the
  company's US listings (`us_listings`). A snapshot without a price (Tiingo's, for an ETF)
  takes one from the quote chain, and `quote_type` tells stocks from ETFs and funds
  (`FUND_TYPES`), whose company figures are not looked up. A missing sector and industry
  come first from the SEC's industry code (`_fill_from_sec`), with no key, and a missing
  market cap last from the price times the SEC's shares outstanding the screener's shared
  stage stored (`_fill_market_cap_from_sec`). A paid Finnhub endpoint
  (`FINNHUB_PREMIUM_PATHS`) refused for one US symbol is refused for every one on the key
  for a day, and each key's Finnhub per-minute limit is remembered 30 days and shared
  through Redis (`recall_finnhub_limit`), so a cold instance paces a paid key at its plan's
  limit. Providers:
  Tiingo, FMP, EODHD, Finnhub, Alpha Vantage. `web/src/lib/keyCoverage.ts` mirrors the order
  for Settings, and a test checks they match. Results
  are cached in each process's memory, and also in Redis when `REDIS_URL` is set
  (`core/cache.py`), which shares them across instances. Data fetched on a user's key is
  cached under a hash of that key (`fetcher.key_scope`), so it is served again only on
  the same key; public data (SEC, Treasury, Fed, ECB, BLS, Ken French) is shared. Daily bars for a signed-in user go through their stored price
  history (`db/price_store.py`): fetched ten years back once, then only the days since,
  sliced for every window, and served when a key is out (`HISTORY_STALE`); a history a
  plan cut short carries `HISTORY_SHORTFALL`, and backtests refuse it with 409
  (`stocks.short_history`) unless `accept_short_history`. Several symbols at once:
  `data/panel.py: fetch_close_panel` (pass `tolerate_failures=True` to leave out the
  symbols that fail instead of raising).
- **Plan usage:** every provider request is counted by `data/usage.record()` (called in
  each `*_get` helper, and an Anthropic client hook) under a hash of the key, flushed to
  `provider_usage` every few seconds. `provider_report()` builds what Settings shows,
  from the provider's own figures where it reports them (EODHD's `/api/user`, Finnhub's,
  EODHD's and Anthropic's headers) and PyQxel's count otherwise. `data/estimates.py` says
  what a page would send before it loads. A limit reached raises `ProviderLimitError`
  with `resets_at`.
- **Versions:** `web/package.json`'s version is the one place it is set (`app/version.py`
  reads it; `/health` and `/me`'s `server_version` report it). Everything saved records it
  in `app_version` (migration 0036); `jobs/versions.py backfill` marks one account's older
  work. Release notes are `docs/releases/vX.Y.Z.md`. The apps send `X-PyQxel-Version`;
  `core/app_versions.py: MinimumAppVersion` answers apps below `MIN_APP_VERSION` (never
  above the server's own), and headerless requests from the apps' origin (v0.1.0, v0.2.0),
  with 426, and `api_keys.app_version` records the version each sign-in last used.
- **Email:** every email goes through `api/mail.py: deliver` (or `deliver_later` for
  notices): `db/sent_emails.py` counts the last 24 hours across instances (asked-for
  emails stop at 350, all at 450, under Gmail's 500) and stops email for an hour after a
  failure on PyQxel's side (`EmailError.ours`); routes someone waits on send before
  answering and say why when they cannot.
- **Dates:** every "today" and every day a moment falls on is New York's (`core/clock.py`:
  `market_today`, `market_day`), since the server runs in UTC; moments are stored in UTC.
- **Errors:** providers raise `DataFetchError` subclasses. Endpoints turn them into HTTP
  errors with `stocks.upstream_error()`: no key → 403, plan → 402, unknown symbol → 404,
  else 502. Too little data (`stats/volatility.InsufficientDataError`) → 422. Database
  down → 503, while the computed result is still returned, unsaved.
- **Claude:** `ai/claude.py` (the shared client, its errors, and `write_structured` and
  `stream_structured`), `ai/stock_report.py` (stock reports), `ai/portfolio.py` (reviews),
  `ai/picks.py` (Claude's Picks), `ai/strategy_assistant.py` (strategy code), prompts in
  `ai/prompts.py`. Each
  streams over SSE (`fastapi.sse.EventSourceResponse`) with `thinking`/`report`/`result`/`error` events,
  uses the user's `X-Anthropic-Key`, counts against AI limits (`research.check_ai_limits`)
  and is cached for `ANALYSIS_CACHE_TTL_SECONDS`; the same request sent again while the first is still being written waits for it and takes its result (`ai/cache.py: analysis_slot`, `request_slot`). `ai/external.py` builds the same
  prompt for pasting into claude.ai, and parses the answer brought back. A picks' or review's prompt is
  fitted under the 1,000,000-token window by `ai/prompt_budget.py: fit_to_window`
  (`picks.fit_picks`, `portfolio.fit_review`): counted on the user's key with Anthropic's
  token counting, else estimated, then trimmed least likely first, with a notice; exports
  return the count as `prompt_tokens`. With `brief_articles` (picks and reviews), the
  company articles are written up in `BRIEF_ARTICLE_CHARS` (`stats/evidence.py:
  candidate_article_chars`; `ai/articles.py: BRIEF_SCOPE`) instead of in full. Documents Claude
  reads are Markdown (`data/markdown.py: html_to_markdown`): SEC filing sections, and the
  articles behind the news that matters most (`data/articles.py: with_article_texts`),
  read by Anthropic's web fetch tool on the user's key (`ai/articles.py`, registered with
  `use_remote_reader` at startup), or by the server itself only where `article_pages_allowed` (a long one then written up shorter by `condense_with_claude`, `use_condenser`). An article that cannot be read gives its place to the stock's next most important one of the same side, in up to `MAX_READ_ROUNDS`, and publishers a reader never gets (`SERVER_UNREADABLE`, `WEB_FETCH_UNREADABLE`) are not tried; every headline is kept. The stocks that matter most (`picks.PRIORITY_NEWS_GROUPS`, a review's `REVIEW_PRIORITY_GROUPS`) get at least `PRIORITY_ARTICLES_EACH` articles, read first, and the rest share what is left (`stats/evidence.py: article_shares`). Each report, review, and list of picks records
  the model and the effort it was written at (`effort`, from `ANTHROPIC_EFFORT`; for a pasted analysis, the model Claude named and the `effort_used` the person noted, `ai/external.py: outside_effort`). Each wait's gathering is planned by `picks.plan_requests`, and `wait_plans` (the `/wait-plans` routes) shows what each wait would gather, by group (`picks.fetch_order`); a stock report's (`research.read_analysis_wait_plans`) counts what it would send now (`report_finnhub_requests`) beside what the key has sent this minute (`fetcher.finnhub_sent_this_minute`), and marks the waits that can add something (`adds`) with `estimated_seconds`; the picks' and reviews' `picks.wait_plans` do the same, from `FetchPlan.requests` and the articles read (`gather_seconds`). A stock report gets what the picks get of a security through `picks.screened_security` and `security_facts`. With
  `web_search`, a report first runs `ai/web.py`: a separate, unstructured request with
  Anthropic's web search tool (structured outputs cannot carry citations), whose cited
  statements become numbered `WebFinding`s in the context's `web_research`, streamed as
  `search` events; a failed search adds `WEB_FAILED_NOTICE` and the report goes on.

## Where things are

| Feature | Endpoint | Data | Stats | Models | Storage |
| --- | --- | --- | --- | --- | --- |
| A fund's holdings and costs | `stocks.py` (`/{symbol}/fund`); also in AI reports (`research.py`) and portfolio reviews (`funds`, sectors looked through) | `funds.py` (Alpha Vantage `ETF_PROFILE`, then a paid Finnhub plan's `etf/profile` or `mutual-fund/profile` with holdings where Alpha Vantage has no costs, then a paid FMP plan's `etf/info` and `etf/holdings` or EODHD's fundamentals, then figures of the holdings from the screener or Finnhub), `fund_filings.py` (SEC N-PORT holdings, public) | `fund_stats.py` (holdings-weighted figures, `look_through`) | `stock.py` (`FundProfile`) | `db/screener.py: company_figures` |
| Quotes, history, volatility | `stocks.py`, `quotes.py` (WebSocket) | `fetcher.py` | `garch.py` (the `arch` package), `ewma.py`, `volatility.py`, `indicators.py` | `stock.py`, `volatility.py`, `quote.py` | |
| Factor regression | `factors.py` | `data/factors.py` (Ken French, else `etf_factors.py`: estimates from ETF prices, every factor or the market alone, `factor_notice`) | `stats/factors.py` | `factors.py` | |
| Fundamentals, valuation | `fundamentals.py` | `sec_edgar.py`, `fundamentals.py`, `xbrl_instance.py`, `alpha_vantage.py`, `finnhub_financials.py`, `exchange_rates.py` (ECB, then the Federal Reserve's H.10, then keys: FMP, Tiingo's free FX feed, EODHD's real-time rate, Alpha Vantage) | `valuation.py` | `fundamentals.py` | |
| News, signals, metrics, alternative data | `news.py`, `signals.py`, `metrics.py`, `alternative.py` | `news.py` (Finnhub, then `tiingo_news.py` (a paid plan's News API, per company, and the general market's), then `keyed_news.py` (a paid FMP plan's company and market news, then EODHD's free company news), then `alpha_vantage_news.py`: one paid market-wide feed serving every company and `markets.fetch_any_market_news`), `signals.py` (Finnhub's signals, `finnhub.fetch_signal_parts`, with each part it cannot give asked of FMP, Alpha Vantage, and EODHD in turn; `sources` names them), `keyed_metrics.py` (Finnhub's key metrics, else FMP's, EODHD's, or Alpha Vantage's; `source`), `kept.py` (FMP and EODHD answers kept under the key's hash, `fmp_json`, `eodhd_json`), `finnhub.py` (a paid plan's `price_target` in the signals, never asked of a key Finnhub reports on the free plan), `alternative.py` (SEC filings from EDGAR, keyless) | `stats/news.py`, `signals.py`, `alternative.py`; `stats/sentiment.py` (each article's good or bad news: Alpha Vantage's score, else a word list on the headline; `balance_sentiment` keeps each stock's most important good and bad story among those given and read) | same names | |
| Markets page; the backdrop of every AI report | `markets.py` (`fetch_market_context`, `fetch_picks_backdrop`, `fetch_economy`) | `data/markets.py`, `calendars.py` (without Finnhub: earnings and IPOs from Alpha Vantage, FMP, or EODHD; holidays and market hours by the NYSE's rules, `stats/schedule.py`), `fomc.py`, `economy.py` (the Treasury's yield curve and the BLS's inflation and jobs, keyless) | `stats/markets.py`, `stats/economy.py` | `markets.py` (`MarketContext.economy`) | |
| Screener, search | `screener.py`, `search.py` | `universe.py` (FMP on `SCREENER_FMP_API_KEY` alone) | `screening.py`, `peers.py` | `screener.py` | `db/screener.py`; refreshed by `jobs/screener.py` (shared SEC first stage, then the shared universe, built only with the screener's licensed key). A shared universe is shown only when its run is `licensed` (`shows_universe`). Search, AI reports' peers, and the earnings calendar's sizes read `visible_universe`: the user's own, else a shown shared one |
| A user's own screener (nightly refresh) | `account.py` (`/me/nightly-refresh`); `screener.py` reads it | `screener_metrics.py` (Finnhub metrics, paced by the key's plan as Finnhub's `X-Ratelimit-Limit` reports it, price histories, a full refresh's missing prices from Tiingo's one-request IEX snapshot (`fetch_last_prices`, else a paid EODHD or FMP plan's whole-market prices, `fetch_bulk_last_prices`, else Finnhub quotes), the US ETF list: all of it once a week, `nightly_refreshes.etfs_scanned_at`, the kept ETFs other nights), `index_members.py` (the S&P 500's and Nasdaq-100's companies from IVV's and QQQM's N-PORT filings, stored in `screener_index_members` by the shared refresh's SEC stage and read by `db/screener.py: index_classes`, which asks the SEC live only when none are stored), `db/screener.py: foreign_companies` (international stocks), for the sets in `nightly_refreshes.universes` and its `custom_symbols`, combined by `jobs/nightly.py: choose_listings` so each security is asked once; `db/refresh_coverage.py` lists what those settings cover from stored data alone (`/me/nightly-refresh/tickers`, `/coverage`), and `/custom-symbols` adds tickers without touching the keys | `screening.py: user_screen_metrics`, `etf_screen_metrics` (rows with `asset_type` `etf` have no company figures, CIK, or market cap) | `nightly.py`, `screener.py` | `db/nightly.py`, `user_screener_*` tables; run by `jobs/nightly.py`, which the service starts when a refresh is due (`api/internal.py`, called hourly by Cloud Scheduler; `core/cloud_run.py`), whole, or with `NIGHTLY_BURSTS` in one-minute bursts (`run_burst`: one minute's Finnhub allowance, `screener_metrics.fetch_metrics_burst`, claimed by a conditional UPDATE on a lease at least 61 s after the last; progress and staged metrics in `db/refresh_progress.py`, deleted when the run ends), finished by the job (`finish_ready_runs`, or `python -m app.jobs.nightly finish`), a run with no progress for 30 minutes failed (`end_stalled_runs`); in production the hourly call starts them (`start_burst_runs`) and `POST /internal/nightly-tick`, every minute with its own OIDC audience, sends them and starts the job for those done (`nightly.tick`, a `JOB_STARTING` lease so it starts once), answering from a Redis mark without touching the database while none is in progress, so Neon can sleep |
| Billing for nightly refreshes (at cost) | `billing.py` (`/me/billing`: status, top-up with `save_card`, `auto-top-up`, `card`, portal, `refund-request` (emails `REFUND_REQUEST_EMAIL`, the support inbox, once a day, nothing typed); `subscription` now answers 409, since automatic top-ups replaced it); `api/webhooks.py` (`/webhooks/stripe`, signed events) | `billing/stripe_api.py` (Checkout, the portal, meter reports, `handle_event`; catalog made by `jobs/billing.py setup`; `jobs/billing.py refund <email>` returns an account's unused credit without Stripe's fee, `refund_credit`) | `db/billing.py: run_cost_micros` (a refresh's share of the job's time at Cloud Run's rates, each moment split among the refreshes running in it by `JobClock`), `burst_cost_micros` (its bursts' share of the service's time at its request-billed rates, `SERVICE_*_SECOND_USD`) | `billing.py` | `db/billing.py` (`billing_accounts`, `billing_entries`, in micros; `charge_usage` takes credit first, then the subscription; `refresh_paid_for` gates `db/nightly.py`'s due refreshes and scheduled picks on credit covering `expected_run_micros`; without a subscription, `run_budget` stops a run at the credit and usage never takes it below zero); usage is reported, and automatic top-ups are made (`stripe_api.run_auto_top_ups`, off-session PaymentIntents with tax from Stripe Tax's calculations, `db/billing.py: due_auto_top_ups`), on the hourly `/internal/nightly-refresh` call, so the job never holds Stripe's key (`NIGHTLY_BILLED` tells it billing is on) |
| AI stock report | `research.py` (stored reports listed, read, and deleted under `/analyses`; Carhart's factors and, from Ken French's library alone, `factors_five`; GARCH, else `volatility_ewma`; the news card's overview in `news`) | everything above; `ai/web.py` with `web_search` | | `research.py`, `web.py` | `db/analyses.py` |
| A stock's peer table (the Stock page's Peers card; `context.peer_table` in reports) | `peers.py` (`/{symbol}/peers`, `build_peer_table`, which the report calls with what it fetched) | `data/peers.py` (FMP `stock-peers`, kept a day), Finnhub's peers with its key metrics, `finnhub.fetch_key_metrics` for a peer the screener lacks | `stats/peers.py` (`choose_peers`: listed by both providers, then nearest in size, then the screener's industry by size; `PEER_TABLE_SIZE` 6) | `peers.py` | `db/screener.py` (`peer_group`, `universe_stocks`) |
| Claude's Picks | `picks.py` (`/picks`, `/stream`, `/latest`, list, prompt and import, delete; `/performance` and `/{id}/performance`: each list's and pick's gain since it was made against SPY, QQQ, DIA, IWM, or VTI, priced by `fetch_close_panel` and measured by `stats/picks_performance.py: track` until the holding period ends, each pick bought only when its `PickOrder` would have filled on daily bars, `stats/picks_orders.py: replay`; orders are settled when the picks are made, `settle_orders`, each limit or stop-limit order's optional alternative (`PickOrder.instead`, a candidate neither picked nor held, bought when the pick opens at or above `switch_above` or its order ends unfilled, replayed as `switched_to`; or, with `kind` `add_to_pick`, more of another pick, guarded by that pick's exits) kept by `settle_alternative`, which drops a `switch_above` more than `SWITCH_GAP` above the limit, each limit's deadline (`move_after`, dated `move_on`, which brings `cancel_after` forward), a limit over `LONG_HORIZON_WEEKS` with no alternative falling back to `buy_at_market`, and Claude's check behind each price (`return_at_limit`, `upside_at_limit`, `downside_at_limit`, `limit_check`); each list's `order_cost` (its orders against `market_twin` buys at the first open), `idle_money`, `idle_sessions`, and `order_review` (how each limit went, added to a recurring list's handoff by the web, and for scheduled picks by the server: `with_scheduled_handoff` puts the previous list's handoff block, `stats/handoff.py`, into the stored request's context once that list's period is over), summed in the record's `order_costs`; `through_next_open` (one list only, `_next_open`; the record refuses it) measures what is held at the period's end to the next session's open; and moved to the latest quotes when the screener's prices are older than the last close, `priced_report`; each list's risk and hit rate, `stats/picks_stats.py` via `picks_performance.list_stats`, ratios from 20 trading days against Treasury bills; `/record` measures chosen lists as one record, `picks_performance.record`) | the screener (`db/screener.py: screen` once per lens, `universe_stocks`, `universe_companies` for sector ranks and medians), `markets.fetch_picks_backdrop` (more headlines, deal news, FOMC meetings through the holding period, and a calendar of earnings, IPOs, and holidays as long as the period, four weeks to a quarter: `backdrop_days`), the S&P 500's members (`index_classes`), and for `events_shortlist` (up to 60 stocks) each one's news, keyless EDGAR filings (`alternative.fetch_company_filings`, 8-K items in words), and signals (analysts' ratings, earnings surprises, insiders' trades, as table columns: `stats/picks.signal_facts`), as far as `plan_requests` fits them in the minutes the person will wait (`wait_seconds`; `fetcher.finnhub_patience` waits out Finnhub's minute) | `stats/picks.py` (`LENSES`: the screener's leaders on each measure, `merge_candidates`, `with_sector_percentiles`, `sector_snapshots`, `with_listing_facts`, `candidate_events`) | `picks.py` (`Horizon` of years, months, and weeks; the candidates go to Claude as a CSV table, `ai/picks.py`) | `db/picks.py` (`claude_picks`); with `whole_screener`, a first pass (`ai/first_pass.py`, on `FIRST_PASS_MODEL`, Sonnet; `stats/first_pass.py` splits the eligible screener into sector parts and joins their answers; `/picks/first-pass/estimate`, `/prompt`, `/import` for the two steps outside the app) shortlists securities, its wildcards' news always fetched, beside the leaders; each likeliest stock and holding names its closest competitors (`stats/competitors.py`, `picks.named_competitors`, from the screener, plus Finnhub's peer lists on longer waits, `plan_requests`' last step), the rest of whose figures are `competitor_figures`; a rebuild (`rebuild`, `cash_available`) values the shown holdings with cash (`rebuild_values`) and settles the sells Claude gives, adding any it left out (`with_sells`, `settle_report`), and makes a market sell of every limit sell whose money the buys need (`with_funded_buys`; the record likewise counts a buy only once its money exists, `picks_performance._late_money`); with two or more portfolios and `cash_by_portfolio` (rebuild) or `amount_by_portfolio` (new money), the plan is made for each account (`PicksRequest.per_account`, `account_snapshots` into `context.accounts`), each pick's `allocations` checked and fitted to each account's money (`with_allocations`, else one combined plan with `account_notice`) and the sells placed in each account (`account_sells`); each shown portfolio's sales count as taxed by its type unless in `untaxed_portfolios` (`portfolio_sales_taxed`); the latest go to every portfolio review as `context.claude_picks`, and the screener filters on them with `symbols` |
| What a user enters in the app (drafts, screens, answers, choices) | `saved.py` (`/me/saved`) | | | `saved_state.py` (refuses names of keys or sign-ins) | `db/saved_state.py` (`saved_state`); the web's `lib/savedState.ts` mirrors localStorage into it |
| Backtests | `backtest.py` (`load_factors`: cash interest from the Treasury's bill rates, Ken French's before 2002) | `fetcher.py`, `panel.py`, `factors.py`, `treasury.py` | `backtest.py` (one asset, a portfolio, replayed custom weights), `cross_section.py` (rank a universe), `metrics.py` | `backtest.py` | `db/backtests.py` |
| Portfolio | `portfolio.py` (every review is stored and listed: `/analyses`, `/analyses/{id}`, delete; prices in dollars, a listing abroad's converted by `exchange_rates.dollars_per_unit`; also each holding's gain over a window, `/changes`, and 52-week range, `/ranges`; reviews of one portfolio or of 2 to 5 chosen together, `portfolios` with `group_mode` `combined` (one plan, stored apart) or `separate` (an `AccountPlan` and `account_orders` for each account, shown as each member's latest; `with_accounts`, `_account_plans`, `_orders`), each account's type and contribution room (`/account`, `db/holdings.py: account_settings`) and the IRS limits (`/contribution-limits`, `data/contribution_limits.py`, kept by hand), given the latest Claude's Picks, screener candidates when asked (`candidates`, `picks.screener_candidates`: the picks' lens leaders narrowed by kind, sector, and size, with their news and signals after the holdings' in `holding_facts`, sent as `screener_candidates`; `candidates.whole_screener` runs the picks' first pass over the screener that fits, `portfolio._with_first_pass`, with `/analysis/first-pass/*` for outside the app; each holding's `recent_volatility` is an EWMA estimate from the closes the review already has) and, through `with_holding_facts` and `picks.holding_facts`, what the picks get for each holding: screener figures and sector ranks, next earnings date, news, SEC filings, and the market and deal headlines) | `panel.py`, `cash.py` (money-market funds) | `panel.py` (aligned returns, `usable_return_panel` drops what it cannot use), `copulas.py`, `monte_carlo.py`, `portfolio_risk.py`, `rebalance.py` (orders), `performance.py` (window changes, 52-week ranges) | `portfolio.py`, `simulation.py`, `portfolio_analysis.py` | `db/holdings.py` (5 portfolios per account, `MAX_PORTFOLIOS`), `simulations.py`, `portfolio_analyses.py` |
| Plan usage, estimates, stored prices | `usage.py` | `usage.py`, `estimates.py`, `fetcher.py` (the store) | | `usage.py` | `provider_usage*` tables, `db/price_store.py` |
| Times shown before AI reports | the `/wait-plans` routes (`WaitPlans.writing_seconds`, `web_search_seconds`) and the first pass's estimate | | `timing.py` (estimates of Claude's stages by kind and effort, `correction`) | | `db/timings.py` (`stage_timings`: each in-app stage's time beside its estimate, no user; `timed`, `timed_writing`, `timing_factor` scales the next estimates by recent runs) |
| Coding assistant (on `ASSISTANT_MODEL`, Sonnet by default) | `strategy_assistant.py` (`/backtests/assistant`) | |  | `strategy_assistant.py` | counted in `db/portfolio_analyses.py` |
| Accounts, sign-in | `account.py`, `signin.py` (website and native app; the app's one-time codes), `password_signin.py` (email and password; a link emailed to choose the password makes the account, so nothing joins an address before it is proven), `two_factor.py` (optional TOTP: `/me/two-factor` in Settings; every sign-in's first step gives a token that `POST /auth/two-factor` trades with a code for the key, or for an app sign-in in the browser, its `pyqxel://signin` link; password sign-ins without `two_factor`, from released apps, get 401 saying how to finish; the last recovery code brings a new set; lost phone and codes: `/auth/two-factor/recovery` emails a link that turns it off after 24 hours, `db/two_factor.py: start_recovery`, `finish_recovery`, `cancel_recovery`; turning it on needs a sign-in from the last hour, `db/users.py: signed_in_recently`; an emailed password link's new password waits on the challenge, `pending_password_hash`) | | `core/totp.py` (codes, recovery codes) | `account.py`, `two_factor.py` | `db/users.py` (also `app_sign_ins`), `db/passwords.py` (`email_links`, `users.password_hash`), `db/two_factor.py` (`users.totp_secret` Fernet-encrypted, `totp_last_step` so each code works once, hashed `two_factor_recovery_codes`, `two_factor_challenges`, `two_factor_recovery_cancels` (every cancel link sent), and `two_factor_failures`, the per-account limit), `app_settings.py`; `core/oauth.py` (GitHub, Google, Apple, off by default), `core/passwords.py` (Argon2id), `core/email.py` (Gmail over SMTP, or the log with `EMAIL_TO_CONSOLE`), `core/security.py` |

Custom strategies never run here. The browser runs them (see `web/CLAUDE.md`) and posts
positions or weights to `/backtests/custom`. The server only scores them. The Python
harness the browser runs lives at `web/src/runners/python/harness.py` and is tested by
`tests/test_strategy_harness.py`.

## Conventions

- **Schemas:** one Pydantic model per request and response, every field with a
  `description` (it becomes the API docs and the frontend's types). Shared types such as
  `PortfolioPeriod`, `SymbolList`, and `MAX_SYMBOLS` (40) live in `models/portfolio.py`.
- **Route docstrings:** they become the OpenAPI description. Say what the route does and
  every error status it returns.
- **Database:** add the table to `db/tables.py`, add a migration, add the user-owned
  table to `db/users.delete_user`. A test checks that every table with `user_id` is
  emptied there.
- **CPU-heavy stats:** run in `asyncio.to_thread`. Simulations are limited by
  `_simulation_slots`.
- **Tests:** offline, one file per feature (`tests/test_<feature>*.py`). Fakes are
  patched on the endpoint module. `conftest.py` gives every test a fresh SQLite
  database and a signed-in user. Tests marked `live` and `paid` call real services and
  need `--live` or `--paid`.
