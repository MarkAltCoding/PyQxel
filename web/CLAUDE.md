# The web app (`web/`)

React 19 + TypeScript on Vite, TanStack Query for data, ECharts for charts, CodeMirror 6
for the strategy editor. Routes are in `src/routes.tsx`, inside `components/Layout.tsx`; a page that fails, or whose code cannot load after an update, shows `RouteError`. `api/client.ts` throws `NetworkError` when the request never reached PyQxel, or a Wi-Fi sign-in page answered instead. The
signed-in pages load lazily (`lib/pageCode.ts`, `LazyPage`), each its own chunk: a tab shows its page's heading and outline (`PageSkeleton`) at once while its code or the saved settings are on their way, and the other pages' code (never data) is fetched once the first page has settled (`Layout`'s `usePagesAhead`). What a prompt for Claude outside the app was built from, and answers not yet saved, are kept in the browser under the account that made them (`lib/exportedPrompts.ts`); signing out by hand asks whether to keep them (`SignOutDialog`). A field for a provider's key is a `KeyField`: hidden on screen, but not a password field, so no password manager fills its neighbors.
Styles are one file, `src/styles/global.css`, with color tokens on `:root` and dark-mode
overrides. Use the tokens (`--surface`, `--text-secondary`, `--good-mark`, …), never raw
colors. Blue text (links, labels) uses `--accent-ink`, not `--accent`, which is too light for
text; `e2e/accessibility.spec.ts` runs axe's WCAG AA checks on every page in both themes.
`scripts/third-party-licenses.mjs` writes the open-source notices the terms link to, on each build.

## Data

- `api/endpoints.ts` has one function per API route. Use them, not `fetch`.
- `api/client.ts` sends the API key and the browser's provider keys
  (`lib/providerKeys.ts`) with every request, and throws `ApiError(status, detail)`.
- `api/types.ts` names the generated `api/schema.d.ts` types. Never edit the schema:
  `scripts/check.sh` regenerates it from the API.
- Claude's streams: `api/sse.ts` reads Server-Sent Events, and `api/aiStream.ts` turns
  them into progress plus a result.

## Pages

| Page | Main pieces |
| --- | --- |
| `StockPage` | Four tabs, child routes of `/stocks/:symbol` so the page and its `LoadGate` answer stay between them (the gate estimates every tab; a card's data loads when its tab opens; a link to `#card` moves to its tab, `CARD_TABS`): Overview (the stat tiles, price, fund holdings or key metrics, peers), `/risk` (factors, volatility), `/news` (news, signals, alternative data; left out for a mutual fund), `/report` (the AI report); the period picker shows on the first two. `PriceChart`, `FactorChart`, `VolatilityChart`, `FundCard` (an ETF or mutual fund's costs, holdings, asset mix, bond figures, and the figures weighted from its companies, in place of a company's; a mutual fund has no news or metrics cards), `MetricsCard`, `SignalsCard`, `NewsCard` (paged by `Pager`), `PeersCard` (the stock beside a few competitors, `/peers`; cards on a phone), `AlternativeCard`, `AnalysisPanel` (AI report; every stored report, this stock's or every stock's, in `SavedReports`, one of this stock's opened in place of the latest) |
| `MarketsPage` | market news (paged), event calendar (`lib/calendar.ts`) |
| `PortfolioPage` | Three tabs, child routes of `/portfolio` (the portfolio picker above them; a link to `#card` moves to its tab, `CARD_TABS`): Holdings (the holdings card), `/risk` (late-listing cutoff, simulation, co-movement), `/review` (the AI review and the Claude's Picks link card). `HoldingsTable` (5 portfolios, up to 40 holdings, a holding at 0 shares dropped on Save; sortable, two gain/loss windows and a 52-week range per holding from `lib/holdings.ts`, and an account total), late-listing cutoff, `SimulationCard` (`FanChart`; every run kept, opened again or deleted in `SavedSimulations`), `CopulaCard` (`CopulaHeatmap`), `AccountSettingsFields` (account type and contribution room, with `ContributionLimitsNote`; `lib/accounts.ts`), `PortfolioReviewCard` (one portfolio, or 2 to 5 chosen together as one or each with its own plan, goals shared or per account, per-account cash; remembered as `pyqxel.reviewGroup`; every saved review in `SavedReviews`, a row opening it in place of the latest; "Let the review see my latest Claude's Picks", `include_picks`; "Suggest buys from the screener", `ReviewCandidatesField` and `lib/reviewCandidates.ts`: kinds, sectors, sizes, count, and added tickers through `PicksCandidates` without its list, and the same `WholeScreenerOption` and `FirstPassOutside` as the picks, sent as `candidates`), and beneath it a link card (`link-card`) to Claude's Picks |
| `ScreenerPage`, `RefreshSchedulePage` | Under `/screener`, joined by `ScreenerTabs`. `RefreshSchedulePage` (`/screener/refresh`) is the one home of `NightlyRefreshCard`, and of `RefreshTickers` (every ticker the refresh covers, from stored data, `GET /me/nightly-refresh/tickers`); Settings links to it, and it links to Settings' `BillingCard`. |
| `PicksPage` | `/picks`, a main tab (the old `/screener/picks` redirects, `MovedTo`), in two tabs that are children of one route, so the page and a list being written stay mounted between them: Your Picks (`/picks`: the shown list, its performance, and the saved lists) and Make New Picks (`/picks/new`: the form as four cards, `picks-form`, `picks-money`, `picks-candidates`, `picks-research`, then an `.action-bar` kept in view at the window's bottom (left in place, `.static`, while it offers a list made in the background) with a one-line summary of what is asked, then `ExternalClaude` and `PicksSchedule`; getting picks opens Your Picks, where the list is written; an older `/picks#picks-form` link moves to `/picks/new`). A header around `components/ClaudesPicks.tsx` (`tab` prop; it holds the state, while `PicksFormCards`, `PicksRun`, `PickCard`, `PicksReport`, `PicksHandoff`, and `AccountOrdersList` draw the parts), which the Screener and Portfolio link to. The shown list's `PicksRun` has three tabs, Picks, Performance, and Saved Checks (`#picks-performance` and `#checks` open the last two; `?list=` opens a list, as the checks' email links), with `ChecksNotice` above them and `AutomaticChecksSwitch` and `FollowSwitch` (`components/PicksFollow.tsx`, `lib/follow.ts`: whether a rebuild's portfolios keep in step with it, chosen at first by "Keep this portfolio in step with the list" in the money card, `followPortfolio`; the Holdings card says so in `FollowedNotice`, and `useFollows` asks the server to bring them up to date when either page opens) in the header (`components/PicksChecks.tsx`, `lib/checks.ts`: an evening's flags, never advice to sell, and consent before market data keys are stored); `AutomaticChecksOption` in the form chooses them for a new list. `RunCheckButton` (`components/PicksClaudeCheck.tsx`) sits beside the switch: its options run a Claude check in the app (streamed) or outside it (`ExternalClaude`, behind a disclosure), either one marked "My last check before my next picks" (`for_next_picks`) to have it write a note for the next list, which `CheckCard` shows and the handoff carries, and a finished check opens Saved Checks; the notice's "Run a Claude check" opens them. `CheckCard` lists a Claude check's advice a line per holding, the reason on click, and has a Delete whose confirmation names the later Claude checks it takes too (`lib/checks.ts: laterClaudeChecks`, `deleteNote`). It shows: the holding period in years, months, and weeks and the rest of the profile (`lib/picks.ts`), the latest or an earlier list of Claude's Picks as `PickCard`s (a recurring list's handoff toggled in and out of the next picks' additional context as a labeled block, `lib/handoff.ts`) with the screener's figures and the orders to place at a broker (`lib/pickOrders.ts: orderSteps`; for a plan made for each account, `accountOrders` groups them by account in `AccountOrdersList`, from each account's cash or new money typed in the form, `cashBy`, `amountBy`, `splitAmount`), how the shown list has done against a benchmark (`components/PicksPerformance.tsx: PicksPerformanceCard`, the backtest's `EquityChart`; its orders against market buys and the cash they left idle; "Include the move to the next open", remembered per list by `lib/picks.ts: storeNextOpen`; "Include checks", shown once the list has a Claude check, adjusts it by the checks' advice, with check buys as rows and the checks' sales and fills as `EquityChart` `marks`, and `SavedPicksCard` has its own for the saved lists and the track record; its `order_review` joins the handoff, `lib/handoff.ts: handoffWithOrders`), every saved list with its return in `SavedPicksCard` (a row opens it; the benchmark is remembered by `lib/picks.ts`; ticked lists, or a quick choice from `lib/picksRecord.ts`, are measured together in `PicksRecordPanel`, `#picks-record`), each list's risk and hit rate (`components/PicksStats.tsx`), the holdings of chosen portfolios shown to Claude (`holdings_portfolios`), each with a box for whether its sales are taxed this time (`untaxed_portfolios`, ticked when its account type is untaxed, `lib/accounts.ts: UNTAXED_SALES`; with none shown, one box sends `untaxed_account`), tickers added to the candidates and every candidate searchable (`components/PicksCandidates.tsx`, `added_symbols`, `POST /picks/candidates`; each added ticker's refresh status from `POST /me/nightly-refresh/coverage`, and one click adds it to the refresh, `POST /me/nightly-refresh/custom-symbols`), `PicksSchedule` (weekly and monthly picks, with a conflict check against the refresh), "Weigh the whole screener" (`WholeScreenerOption`: the shortlist's size and the first pass's estimated tokens, cost, and time; outside the app, `FirstPassOutside` is step 1 of `ExternalClaude`'s `firstStep`), and "Show in the screener", which opens `ScreenerPage` with `?picks=` on its `picks` universe choice (a screen with `symbols`) |
| `BacktestPage` | Each setup form is a card with a heading and its fields in labeled `.form-group` fieldsets (what to trade, the strategy's settings, test conditions; a group with no fields for the choice is left out by CSS). Tabs (links, `?mode=universe`): Single Ticker (or Two) (`mode` absent; a stock, ETF or fund): built-in rules or custom code, with "Also trade" for several symbols. Across Tickers: `CrossSectionalBacktest` (rank by a signal), or the same component with `across` (code that trades every ticker it names, `lib/tickers.ts`) |
| `SettingsPage`, `SignInPage`, `PrivacyPage` | Settings has three tabs, child routes of `/settings`: Keys (`key-coverage`, `provider-keys`, `data-coverage`, `plan-usage`, the refresh link card), Spending (`/settings/billing`: `billing`, `ai-limits`, `admin`), and Account (`/settings/account`: `two-factor`, `sign-ins`, `linked-accounts`, `delete-account`, the version); a link to `/settings#card`, or Stripe's return to `/settings?billing=…`, moves to the tab that holds it (`CARD_TABS`), so link to the tab itself. Settings shows each key's plan usage (`KeyUsage`, `lib/usage.ts`; plan choices kept in the browser), each key's parts of the app with a checkbox and a daily limit (`KeyFeatures`, `lib/keyFeatures.ts`: `api/client.ts` sends `X-PyQxel-Feature` and `X-PyQxel-Key-Limits`, leaves out keys turned off, and adds why to an error when the server names a key held back in `X-PyQxel-Held-Back`) and which pages ask before loading, and `SignInsCard` (every working sign-in and script key by its device, `app/core/devices.py`, and when it signed in; this device's marked, the rest revocable; `lib/signIns.ts`). `NightlyRefreshCard` (Refresh Schedule tab) opts in to the nightly refresh of the user's own screener (`lib/nightlyRefresh.ts`) on a schedule (`ScheduleFields`: how often, a calendar of dates, per-weekday times; `lib/schedule.ts`), with the keys it may use and each price-history key's own nightly limit (`PRICE_LIMIT_CHOICES`), what it rebuilds (a set ticks and locks the sets it holds, `SET_HOLDS`) (any of every US stock, every US ETF, Nasdaq, the S&P 500, the Nasdaq-100, and international stocks, plus tickers added with `SearchBox`), and what one refresh spends, and re-sends the keys after one changes. `BillingCard` pays for the refresh at cost (`lib/billing.ts`): credit bought on Stripe's Checkout, optionally saving the card for automatic top-ups (`AutoTopUpChoice`: threshold, amount, forget the card), an older subscription only if one exists, `RefundRequest` (asks for the unused credit back by an email the server sends), and the history; nothing shows on a server that does not bill, and the native app links to the website or, in an App Store build, offers no way to pay (`paymentPlace`). `SignInPage` also signs in with an email and password (`auth/PasswordSignIn`, in the page itself, the native app too), and `SetPasswordPage` (`/signin/password#token=…`) is where an emailed link chooses the password. An account with two-factor sign-in (Settings' `TwoFactorCard`: a QR code drawn by `QrCode` from `uqr`, recovery codes blurred until revealed in `RecoveryCodeList`; `TwoFactorPrompt` in `Layout` offers it after each sign-in until it is on or declined, `lib/twoFactorPrompt.ts`; `pages/RecoverPage` at `/signin/recover` takes the emailed recovery links) finishes each of these in `auth/TwoFactorStep`; a GitHub or Google sign-in comes back as `/signin#two_factor=…`, and one the app started in the browser ends there by opening the `pyqxel://signin` link the server gives. In the native app, `SignInPage` signs in with GitHub or Google through the system browser (`auth/nativeSignIn.ts`); `auth/NativeSignInLinks` takes the `pyqxel://signin` link back to it |

Pages that call providers as soon as they open (Stock, Markets, Portfolio) ask first:
`LoadGate` (or `useLoadGate` in `lib/loadGate.ts` with `LoadGatePanel`) posts what the
page would fetch to `/usage/estimate` and shows the requests each key would spend, unless
nothing would be spent, the user agreed earlier in the tab, or chose to load that page
without asking. Backtests that a plan cut short come back as 409 or `short_history`, and
`ShortHistoryNotice` asks before running on the shorter history (`lib/shortHistory.ts`).

A page split into tabs (Stock, Portfolio, Claude's Picks, Settings) makes them child
routes, so the page stays mounted between them, and wraps each tab's cards in
`components/TabPanel.tsx`, drawn when first opened and kept after, so a result on screen or a
report being written survives a visit to another tab. A card's filters go in a labeled
`.card-filters` row under its title, not beside it.

Every card that has a heading can be minimized to it: write it as `components/Card.tsx`
(`<Card id title>`, its first child the `.card-header` or heading block; `ChartCard` is
one), not a bare `<section className="card">`. The choice is remembered per card id for
the account (`lib/collapsedCards.ts`, `pyqxel.collapsedCards`), a click anywhere on a
minimized card opens it, and a link to `#id` opens it too.

Each card has an id, so a link can end in `#id` (`lib/scrollToHash.ts` scrolls to it,
even through signing in): Stock `price`, `factors`, `volatility`, `fund`, `news`, `signals`,
`metrics`, `peers`, `alternative-data`, `ai-report`; Claude's Picks `picks`, `picks-performance` and `checks` (run tabs), `saved-picks` (Your Picks) and `picks-form`, `picks-money`, `picks-candidates`, `picks-research`, `picks-schedule` (Make New Picks); Portfolio `holdings`, `late-listings`,
`simulation`, `comovement`, `ai-review`, `claudes-picks`; Markets `calendar`, `market-news`; Backtest
`backtest-form` (or `ranking-form`), `strategy-code`, `result`, `performance`,
`allocation`, `stocks`, `saved-backtests`; Screener `screen`, `matches`; Refresh Schedule `nightly-refresh`, `refresh-tickers`;
Settings `key-coverage`, `provider-keys`, `data-coverage`, `plan-usage`, `nightly-refresh` (a link
card), `billing`, `ai-limits`, `two-factor`, `sign-ins`, `linked-accounts`, `delete-account`. Give a new card one too (`ChartCard` takes `id`).

AI reports (`AnalysisPanel`, `PortfolioReviewCard`, `PicksPage`) share
`components/ReportParts.tsx`: `AskedFor` (what a report was made for, `lib/askedFor.ts`, and
the model that wrote it, `lib/modelName.ts`), a verdict with meters, tabs, and a Visual / Full text switch
remembered by `lib/reportView.ts`. Each offers `WebSearchOption` (remembered by
`lib/webSearch.ts`) and `WaitForDataOption`, the one choice `AiOptions` keeps in view outside its fold ("Web search and your own context", named for what it holds; `folded={false}` shows it open where it has a card of its own, as in the picks), each wait named by its time (`waitLabel`) (its "i" lists what each wait gathers, from the `/wait-plans` routes) (how long to wait for data a provider's per-minute
limit holds back, sent as `wait_seconds`; `lib/waitForData.ts`, five minutes by default; where a plan marks waits that add nothing, only the others are offered, each with its `estimated_seconds`, and `effectiveWait` sends the longest useful one; "All data", `ALL_DATA`, sends the plan's `full` wait, and for the picks one past the hour is made in the background, `POST /picks/background`, after consent, its status shown on Your Picks by `BackgroundPicksNotice`, `lib/backgroundPicks.ts`, until dismissed, opened, or its prompt taken (`endBackgroundNote`, per run); a prompt built in the background is shown and offered in `ExternalClaude` by `BuiltPromptNote` whatever the form says now, its request kept as `picksBackgroundPrompt`), asks the effort used outside the app in `ExternalClaude` (`askEffort`, `lib/outsideClaude.ts`); `ArticleWriterChoice` (`components/OutsideArticles.tsx`, `lib/outsideArticles.ts`, one choice remembered for all three, outside the app by default so a prompt costs nothing on the key) sends `outside_articles`: a stock report's export then lists its links for Claude to read in the same chat, said by the export's `note` (`readingNote`); for the picks and reviews a `pending` export shows `ExternalClaude`'s `promptStep`, `OutsideArticles` (each batch to copy, its pasted answer counted by `/picks/articles/check`, the articles' effort, "Build the main prompt" through `/picks/articles/import`, with `background` for a built prompt, or a review's `/portfolio/analysis/articles/import`), in place of the prompt until done, with "Back to the articles" after, shows searches as they happen with `AiProgressDetail`, and lists what
the web search found, with sources, in `WebSources`.

## Custom strategies in the browser

`runners/index.ts: runnerFor(language)` returns a runner (`runners/types.ts`) with
`run(code, bars)` for one symbol and `runUniverse(code, aligned)` for several, both in a
Web Worker that goes off the network once loaded (`runners/lockdown.ts`).

- **Python:** Pyodide; the harness `runners/python/harness.py` validates what
  `strategy()` returns.
- **C++:** YoWASP Clang to WebAssembly. The API given to the code is
  `runners/cpp/pyqxel.h`, compiled with `PYQXEL_UNIVERSE` for several symbols.
- **Starter code:** `editor/starters/`, by `starterCode(language, kind)`, where kind is
  one, several or across. Drafts are kept per kind in localStorage.

## Conventions

- **Every stat, chart, table column, and badge gets an explanation:** an `InfoTip` keyed
  to `lib/glossary.ts`. `Stat` and `ChartCard` require `info`. An entry's `what` is a
  sentence or two, its `formula` uses `_sub` and `^sup` (or `_{…}`, `^{…}`), and detail
  goes in `more`, shown on "More" or when the tip is pinned; a test caps the lengths.
- **Keep text short:** a card's subtitle is one line or two; put the rest behind
  `ReadMore` (a summary, with `more` shown on "Read more").
- **One look:** a page's tabs are `.subtabs` links in its `.page-header` (an underlined
  strip); the accent marks where you are (main tab, page tab) and info notices; a card
  that stands for another page is a `.link-card`; main pages' icons come from `PageIcon`.
- **Reuse the controls:**
  - `Segmented` for a few exclusive choices.
  - `PresetOrCustom` for presets plus a typed number.
  - `MultiToggle` for combinable choices.
  - `Pager` with `lib/paging.ts` for lists.
  - `Notice` and `ErrorNotice` for messages.
  - `SearchBox` for picking a ticker.
- **Formatting** goes through `lib/format.ts` (`percent`, `money`, `number`,
  `signedPercent`, `tone`). Decimals are fractions (0.25 = 25%). Every moment is shown in
  Eastern Time (`dateTime`, `clockTime`, `marketDay`), whatever the device's zone.
- **Billing warnings:** a run the credit would not cover is warned of with
  `lib/billing.ts: creditShortfall` wherever it is started or scheduled.
- **Links that leave PyQxel:** write them as usual, `target="_blank" rel="noopener noreferrer"`.
  In the native app `ExternalLinkGuard` (mounted in `App.tsx`) catches every one, asks with
  `OpenInBrowserDialog`, and opens the system browser; a web view cannot open them itself.
- **Every page has a way in and out:** public pages (the privacy policy) sit in
  `PublicLayout`, which is the app's `Layout` once signed in and a bar with Back and Sign
  in before.
- **Phones and touch:** under 760px the main links are a bottom tab bar (`Layout.tsx`),
  and the bars are padded by `env(safe-area-inset-*)`. Touch screens (`pointer: coarse`)
  get 44px controls and 16px fields, since iOS zooms into smaller text: give a new
  control's small size an override in that block of `global.css`. Nothing may scroll sideways at
  375px: a wide table becomes cards there (`HoldingsTable` with `useMediaQuery(PHONE_QUERY)`,
  `.holdings-cards`), and every placeholder must fit its field (keep them short and put
  guidance in the label or a note).
- **Updates:** `UpdateBanner` (mounted in `App.tsx`) offers a newer signed release in the
  desktop app and installs it (`lib/appUpdates.ts`); it shows nothing in a browser, on a
  phone, or until a newer release is published.
- **Browser storage** only through `lib/storage.ts` (`readStored`/`writeStored`, which
  never throw), under `pyqxel.*` keys. Every such key follows the account
  (`lib/savedState.ts`: loaded by `RequireKey` before any page renders, each write sent to
  `/me/saved` a moment later, removed from the browser, with the provider keys, whenever a sign-in ends: signing out, a 401 for a revoked or expired key, or a start with no sign-in kept; `AuthContext: clearSignedInData`) unless it is in
  `LOCAL_ONLY`: add a key there if it is a secret, a sign-in, or truly this device's own. In the native app, `pyqxel.apiKey` and
  `pyqxel.providerKeys` go to secure storage instead (`lib/secureStorage.ts`, loaded before
  the first render; the Keychain on iOS, a private file on macOS that outlives the app
  until signing out, `src-tauri/src/secrets.rs`),
  whose header holds the app's threat model. `AuthContext` renews a sign-in key in use.
- **Lint:** oxlint fails on exporting non-components from a component file. Put shared
  constants and hooks in `lib/`.
- **Browser tests:** Playwright in `e2e/` (`npm run e2e` after `npm run build`), against
  the real API and a seeded database, at a desktop and a phone's width; `e2e/fixtures.ts`
  signs a page in and fails a test on any error thrown in the page. They reach no market
  data provider, so they cover what the seeded account and universe can show.
- **Tests:** vitest + Testing Library, next to the code (`*.test.tsx`). Fake the API with
  `vi.spyOn(globalThis, 'fetch')`. Mock `charts/EChart`, since jsdom has no
  `ResizeObserver` (see `BacktestPage.test.tsx`). `test/setup.ts` clears localStorage
  after each test.
