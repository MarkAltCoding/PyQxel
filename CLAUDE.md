# PyQxel

A personal investment-research web app: a FastAPI backend (`app/`, Python 3.14) and a React + TypeScript frontend (`web/`, Vite) that FastAPI serves in
production. Market data comes from Tiingo, FMP, EODHD, Finnhub, and Alpha Vantage on each
user's own keys, cheapest first for each kind of data (`docs/data-sources.md`), and from
keyless public sources (SEC EDGAR, the Treasury, the Fed, the ECB). Claude writes stock reports, portfolio reviews, its own picks
from the screener, and strategy code, and can search the web for the reports. Custom strategies run in the browser (Pyodide for Python, Clang compiled
to WebAssembly for C++). Only their positions go to the server, which scores them.

`app/CLAUDE.md` and `web/CLAUDE.md` map each side module by module. Read the one for the
side you are changing before searching the code.

## In production

PyQxel is a live product: v0.1.0 (November 24, 2026) is the first official release, and
people use the website and installed apps. Every change must keep it secure and working.

- **Every released app keeps working.** An installed Mac or iPhone app bundles its own
  pages and calls today's server, and may never update (iPhones cannot update outside the
  App Store, and anyone may skip an update). So the API only grows:
  - Never remove or rename a route, a request or response field, a header the apps send
    or read (`X-*-Key`, `X-PyQxel-*`, `Retry-After`), an SSE event, or an enum value
    an app may send. Add new optional fields with defaults; keep accepting what older apps
    send, and keep sending what they read.
  - Keep sign-in working for every released app: `/auth/*`, `pyqxel://signin`, the app
    collect flow, key renewal, and the origins in `cors_origins`.
  - A database migration must leave every released app's data readable.
  - If a change truly cannot stay compatible, stop and ask first, and plan a path that
    keeps old apps working (a parallel route, or a clear "please update" answer).
- **Old versions must stay secure.** Fix security problems on the server, where every
  version is covered at once, rather than relying on people updating. Never let the
  server trust a check that only the app performs.
- **Before each push:** `scripts/check.sh` and `scripts/check.sh e2e` pass, and a security
  look at what changed (auth, user input, outside links, new dependencies, headers).
  After the push, watch CI. Deploys back up Neon first when a migration changes data.
- **Releases:** only newer versions (`scripts/release.sh`); never delete, replace, or
  re-tag a published release.

## Security rules

Each rule has a test, named after it; a change that breaks one fails the check script. A
new route, table, sign-in path, or outside fetch must keep them, and gets a test of its own
where these do not reach it.

- **A key on every route.** Every API operation needs a PyQxel key, except the health
  checks and the steps of signing in (`PUBLIC_OPERATIONS`, `tests/test_security.py`). The
  internal routes take only Cloud Scheduler's identity token (`test_nightly_trigger.py`),
  and Stripe's webhook only a signed event (`test_an_unsigned_event_is_refused`).
- **Only your own rows.** Every read or change by id also filters by the signed-in user
  (`test_no_route_reads_or_changes_another_accounts_rows_by_id`), and deleting an account
  removes every table's rows for it (`test_deleting_an_account_reaches_every_table...`).
- **The server decides, and answers hold no secrets.** No request has a field for an owner,
  credit, a billing or admin flag, or a key's lifetime
  (`test_no_request_can_set_what_the_server_decides`), and no answer has one for a hash, an
  encrypted value, or a provider's key (`test_no_answer_holds_a_secret_or_names_another_account`).
- **The mailbox alone is never enough.** Every way of signing in asks for the two-factor
  code before a key is issued, whatever the app sends (`test_no_flag_or_app_version_skips_the_code`).
  An emailed link, or a GitHub or Google account new to the account, changes nothing until
  the code and cannot ask for recovery by email (`test_two_factor.py`).
- **A script key is not a person.** A key made for a script cannot make or revoke other keys,
  change linked accounts or billing, or delete the account, where there is another way to
  sign in; a new route under `/me` that changes something has to say which it is
  (`test_every_account_change_says_whether_a_script_key_may_make_it`).
- **Limits that hold.** Attempts are counted by `core/identity.client_address`, never
  `client.host` (`test_attempts_are_limited_by_client_address_alone`); limits on guessing
  are `shared` through Redis (`test_every_guessing_limit_is_shared...`); emails are
  compared through `normalize_email` (`test_a_look_alike_address_does_not_join_another_account`).
  No one address can use up the day's emails
  (`test_one_client_cannot_use_up_the_servers_daily_emails`), and an address is emailed only
  if it can reach no other inbox (`test_an_address_that_would_reach_another_inbox_is_refused`).
- **No account can fill the server.** Streams and live quote connections are counted for each
  account while they are open (`test_every_stream_is_limited_for_each_account`), and saved
  imports by the hour (`test_every_saved_import_is_limited_for_each_account`).
- **Secrets stay secret.** PyQxel keys, sign-in links, and recovery codes are stored only
  as hashes (`test_keys_and_emailed_link_codes_are_stored_only_as_hashes`); two-factor secrets and opted-in provider keys only encrypted
  (`test_the_secret_is_encrypted_and_the_recovery_codes_hashed`, `test_opting_in_stores_*`);
  other provider keys never (`test_provider_keys_are_never_stored`). Keys are never taken
  from a URL (`test_keys_in_the_url_are_refused_over_http`), and logs, error answers, and
  stored errors are scrubbed (`core/redact.py`, `test_privacy.py`); saved settings refuse
  key-like names (`test_keys_and_sign_ins_are_never_saved`).
- **Money changes once.** A change to credit locks the account's row first
  (`test_credit_changes_start_from_the_balance_stored...`), and every change Stripe causes
  happens once per Stripe reference, however often the event comes and in whatever order
  (`test_billing.py`, e.g. `test_a_refund_reported_before_its_payment_still_takes_the_credit`).
- **Outside links stay outside.** The server fetches only providers' and publishers'
  addresses, never a private one (`test_a_connection_that_reached_a_private_address_is_refused`),
  and sends a browser only to its own pages (`test_sign_in_destinations_stay_on_this_site`).
- **Pages run only their own scripts.** The strict Content Security Policy and security
  headers stay, on every answer (`test_responses_carry_security_headers`, `test_answers_given_before_the_app_carry_them_too`); the web app never writes markup
  from a string (`test_the_web_app_never_inserts_raw_html`), and Claude's write-ups are made
  inert (`test_write_ups_are_cut_made_inert...`).
- **Strategies have no way out.** Custom strategy code cannot reach the network from its
  worker, with or without the website's policy, which the installed apps' scripts are served
  without (`web/e2e/sandbox.spec.ts`; `runners/lockdown.ts` closes each way), and the page
  checks every message a worker sends (`workerRunner.test.ts`).
- **Each program holds only the power it uses.** The apps' pages may open a web page, sign in,
  and update, and nothing else (`test_the_pages_of_the_app_may_ask_little_of_the_computer`).
  A workflow's token can only read, its actions are pinned to commits, and the job that
  writes a release runs no packages (`tests/test_workflows.py`).
- **Only versions someone has seen.** Every build installs the pinned versions
  (`test_every_python_package_is_pinned`, `test_every_build_installs_only_the_pins`), and
  updates wait a week (`tests/test_dependencies.py`).
- **The API only grows.** Today's schema keeps every route, field, and enum value of the
  last release, and adds no required request field (`tests/test_api_contract.py`, against
  `tests/released-openapi.json`, which `scripts/release.sh` refreshes).

## Layout

| Path | What it holds |
| --- | --- |
| `app/api/v1/endpoints/` | One FastAPI router per feature; thin, calls `data/` and `stats/` |
| `app/data/` | Fetching from providers (async, with fallbacks) |
| `app/stats/` | Pure computation on pandas: models (GARCH with `arch`), backtests, risk |
| `app/ai/` | Claude: prompts (`prompts.py`), streaming, the coding assistant |
| `app/billing/` | Stripe: prepaid credit, topped up by hand or automatically on a saved card, that pays for nightly refreshes at cost (older usage subscriptions still work) |
| `app/models/` | Pydantic request/response schemas, the API contract |
| `app/db/` | SQLAlchemy async tables (`tables.py`), storage helpers, Alembic `migrations/` |
| `app/jobs/` | CLIs: `users` (accounts, keys), `screener` (the shared screener's nightly refresh), `nightly` (each user's own screener, started by the service when one is due), `billing` (Stripe's catalog and webhook, usage reports, refunding an account's unused credit), `openapi` |
| `tests/` | pytest, offline: every provider is monkeypatched |
| `web/src/pages/` | One component per route: Stock, Markets, Portfolio, Backtest, Screener, Claude's Picks, Settings |
| `web/src/runners/` | In-browser Python/C++ strategy runners (Web Workers) |
| `web/src-tauri/` | The native app (Tauri 2): macOS now, iOS next, then Windows, Android, Linux |
| `web/openapi.json`, `web/src/api/schema.d.ts` | Generated from the API; never edit by hand |
| `deploy/` | Cloud Run deploy script; production DB is Neon Postgres |

## Commands

- **All checks, as CI runs them:** `scripts/check.sh` (or `py` / `web`; extra args go to
  pytest, e.g. `scripts/check.sh py -k portfolio`). It regenerates the OpenAPI schema
  and the frontend types and formats the code first, then prints only failures.
- **Dependencies:** every version installed is pinned: Python's in `constraints.txt`
  (`scripts/pin_python.py` takes the newest a week old), npm's and Rust's in their lock
  files. `python scripts/audit.py` asks osv.dev about all of them, as the Audit workflow
  does each week; an advisory that does not apply goes in its `KNOWN`, with the reason.
- **Browser tests:** `scripts/check.sh e2e` builds the frontend and runs Playwright
  (`web/e2e/`) against the real API, which `scripts/e2e-server.sh` starts on a fresh
  SQLite database seeded by `scripts/e2e_seed.py`, with no provider keys; CI runs them too.
- **Run locally:**
  - API: `venv/bin/uvicorn app.main:app --port 8000`
  - Web: `cd web && npm run dev`, at `http://localhost:5173`. Vite listens on IPv6
    localhost only, so `127.0.0.1:5173` is refused.
  - A throwaway account: `venv/bin/python -m app.jobs.users create someone@example.invalid`
    prints a key. A browser takes it as `localStorage['pyqxel.apiKey']`. Delete it after
    with `... users delete someone@example.invalid --yes`.
- **Native app:** `cd web && npm run tauri dev` opens it on the dev server (local API);
  `npm run tauri build -- --bundles app` builds `src-tauri/target/release/bundle/macos/PyQxel.app`,
  calling the server named in `web/.env.native`. Rust is in `~/.cargo/bin`. The icons
  come from `web/src-tauri/app-icon.svg`:
  `npx tauri icon src-tauri/app-icon.svg --ios-color "#2a78d6"` (in `web/`). The server
  allows the app's origins (`tauri://localhost`, `http://tauri.localhost`) in `cors_origins`.
- **iOS app:** the Xcode project is `web/src-tauri/gen/apple` (from `tauri ios init`; it
  needs `xcodegen`). Xcode builds it only while a `tauri ios` command runs, which
  compiles the Rust side. For the Simulator against a local API:
  `APPLE_DEVELOPMENT_TEAM=<team> VITE_API_ORIGIN=http://localhost:8000 npx tauri ios build --target aarch64-sim --debug --config src-tauri/tauri.local.conf.json`,
  then `xcrun simctl install booted src-tauri/gen/apple/build/arm64-sim/PyQxel.app`. The
  local config's Content Security Policy allows `localhost:8000` (the shipped one allows
  only the server in `web/.env.native`, and a test checks they agree). With `--no-sign`
  the build has no entitlements, so the Keychain refuses it and keys fall back to web
  storage. Building sets `DEVELOPMENT_TEAM` in `project.pbxproj`; do not commit that. A
  debug build's web view is inspectable (`ios_webkit_debug_proxy`). On a phone it runs at
  `tauri://localhost`, an origin the server already allows.
- **Releases and updates:** write `docs/releases/v0.2.0.md` first (changes since the last
  release), then `scripts/release.sh 0.2.0` sets the version in `web/package.json` (its one
  place: the server, the web app, and `tauri.conf.json` read it), commits, tags, and pushes; the Release workflow builds the `.dmg`, the signed update, and `latest.json`,
  which installed Mac apps read to offer "Update and restart" (`lib/appUpdates.ts`,
  `UpdateBanner`). The Mac app on GitHub is not sandboxed, so it can replace itself; the
  App Store build adds the sandbox with `--config src-tauri/tauri.appstore.conf.json` and
  `VITE_APP_UPDATES=off`. The updater's signing key is in `~/.tauri/` and the repo's
  Actions secrets. iPhones cannot update themselves outside the App Store:
  `scripts/install-iphone.sh` builds and installs on a connected phone.
- **App Store:** not submitted; `docs/app-store.md` lists what is in place (advice notice,
  privacy manifest `web/src-tauri/PrivacyInfo.xcprivacy`, Mac sandbox
  `web/src-tauri/Entitlements.plist`, export compliance), the listing and review notes, and
  the steps left. Keep the manifest, the privacy page, and that doc in agreement.
- **Migrations:** `venv/bin/alembic upgrade head` (local Postgres from `.env`). A test
  fails if the models and migrations differ, so every table change needs a new revision
  in `app/db/migrations/versions/` (numbered `00NN_...`; use `batch_alter_table`, since
  tests run on SQLite).
- **Deploy:** manual, from the local checkout:
  `PROJECT_ID=<project> SEC_USER_AGENT="PyQxel <email>" deploy/cloud-run.sh`
  (the real values are in the git-ignored `CLAUDE.local.md`). Migrations run when the
  new version starts. Back up Neon first when one drops data.

## Workflow

- Commit and push straight to `main`; no feature branches or PRs. CI runs on the push:
  watch it with `/opt/homebrew/bin/gh run list --branch main` (`gh` is not on the PATH).
- After changing a Pydantic model or a route, regenerate the frontend's types (the check
  script does), then fix what `tsc` reports.
- Check a UI change in a real browser before calling it done: add or extend a test in
  `web/e2e/` where it fits, or drive the dev server with Playwright from `web/`.

## Traps

- The virtualenv is `venv/`, not `.venv/`. Python 3.14 allows `except A, B:` without
  parentheses, and the code uses it; it is not a bug.
- Limit attempts per client with `core/identity.client_address`, never `request.client.host`:
  uvicorn's `--proxy-headers` takes the first `X-Forwarded-For` entry, which the client
  writes; Cloud Run appends the real one last. Compare emails through
  `core/identity.normalize_email`.
- Every byte the server reads from Neon counts against its monthly network transfer (5 GB
  on the free plan). Select only the columns a step uses, never load a row with a large
  JSON or binary column (`stored_price_history.data`, a refresh's `plan` and `snapshot`,
  `screener_fundamentals.financials`) just to check or update a small field (use an
  `UPDATE`, or `defer`), and reuse what one request already read.
- The shell is zsh: an unquoted `$VAR` holding several words is not split into arguments.
- Provider keys are never stored on the server, except, encrypted, for work a user opts
  in to that runs with no browser: the nightly refresh (market data keys only),
  scheduled picks (the Anthropic key too), a list of picks made in the background (the
  Anthropic key too, deleted when the list ends; a prompt for Claude outside the app made
  there stores market data keys only), and automatic checks on picks (market data
  keys only, reusing the first two's when stored, else kept only with consent while a
  run has checks on). The browser sends them as `X-FMP-Key`,
  `X-Finnhub-Key`, `X-Alpha-Vantage-Key`, and `X-Anthropic-Key` on each request.
- Everything must work on free plans: a free FMP plan prices only a sample of symbols, so
  every kind of data has a chain of keys and keyless sources. PyQxel uses no unlicensed
  source (yfinance and Nasdaq's feed were removed in December 2026); a stored shared
  universe is shown only when `screener_runs.licensed` says a licensed key built it.
- Tests patch names in the module that uses them, e.g.
  `monkeypatch.setattr(portfolio, "fetch_close_panel", fake)` on
  `app.api.v1.endpoints.portfolio`, not in `app.data.panel`.
- Write like the surrounding code: docstrings and comments are full, plain sentences
  about what something is for; user-facing text explains itself to a beginner investor.
- All writing (UI text, `glossary.ts`, the AI prompts, the README, docs, and comments)
  uses American English ("labeled", "behavior", "canceled"), correct grammar, and the
  serial comma: "stocks, bonds, and cash". Identifiers keep their spelling (`aria-labelledby`,
  a `'cancelled'` run kind). Code that writes a list in English uses `listed()`
  (`app/core/text.py`, `web/src/lib/format.ts`), never a bare `join(' and ')`.

## 4. Architecture Guidelines for Claude Code

When generating code and scaffolding this codebase, strictly adhere to the following principles:

1. **Strict Type Annotations & Pydantic Validation**:
   - All Python functions must include type hints (`typing` module / standard modern Python typing).
   - API endpoints must leverage Pydantic schemas for request validation and response serialization.

2. **Modular Architecture**:
   - Keep AI logic (`app/ai/`), financial ingestion (`app/data/`), statistical modeling (`app/stats/`), and API endpoints (`app/api/`) completely decoupled.

3. **Asynchronous Execution**:
   - External market data calls (FMP, Tiingo, Finnhub, SEC EDGAR) and Anthropic API requests must use async/await patterns (`httpx2`, `AsyncAnthropic`) to maintain responsiveness.

4. **Error Handling & Resilience**:
   - Implement graceful fallback mechanisms for rate limits or network issues with financial APIs.
   - Validate market data inputs to handle missing values or non-trading day gaps before passing data into quantitative models.

5. **Get the Most Out of Every Key**:
   - A user should get as much as possible out of whatever API keys they have added, paid or free. Every feature and every kind of data uses every key that can serve it, tried cheapest first (`PROVIDER_ORDER` in `app/data/fetcher.py`, explained in `docs/data-sources.md`), so a free plan's partial answer is used when nothing better is available and a paid plan's fuller one is used when the user has it. A paid plan with more room for a kind of request goes ahead of the rest (`app/data/key_order.py`): a new list of keys to try goes through `fetcher.ask_order`.
   - Data a public source publishes with no key comes before any key: SEC EDGAR, the US Treasury, the Federal Reserve Board, and the ECB (see "Keyless public sources" in `docs/data-sources.md`). Use only sources whose terms allow commercial use, since the app may be sold: not FRED, whose terms forbid commercial use and caching.
   - When adding a feature or a kind of data, check what each provider's free and paid plans give for it, wire in every one that can serve it, and record the findings in `docs/data-sources.md`. When no key the user has can serve something, say which key or plan would, and what free stand-in exists (as a listing abroad names its US listing).

6. **Explain Every Stat, Model, and Graph**:
   - Every stat, model, chart, metric row, or table column added to the web app gets an information icon (`<InfoTip topic=... />`, the circled "i") with a beginner-friendly explanation: what it measures, a rule-of-thumb range of good and worrying values where one applies, and any caveat.
   - Write the explanation as an entry in `web/src/lib/glossary.ts`, and reference it by key. `Stat` and `ChartCard` require an `info` prop, so the build fails until one is given.
   - Keep the "i" beside a heading (in a `heading-with-info` wrapper), not inside it, so the heading's accessible name stays clean.
