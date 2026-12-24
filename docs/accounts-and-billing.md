# Accounts, Privacy, and Billing

**In short:** one account works on the website and in the apps. Your keys pay for your own
use and stay on your device. Your work is seen only by you. Using PyQxel is free; the only
charge is the optional nightly refresh of your own screener, at cost.

* [Accounts](#accounts): signing in, two-factor sign-in, app versions, and emails
* [Your keys and your data](#your-keys-and-your-data)
* [Paying for the nightly refresh](#paying-for-the-nightly-refresh)

## Accounts

### Signing in

With an email and password, or with GitHub or Google, on the website and in the apps
([setup](setup.md#signing-in-with-github-and-google)). Accounts are matched by verified
email, so each way in reaches the same account, and no address joins one before it is
proven by an emailed link. A sign-in key lasts 30 days and renews itself while in use; keys
made for scripts (Settings, or `POST /api/v1/me/api-keys`) never expire.

### Two-factor sign-in

Optional, under **Settings → Account**. After the password, or GitHub or Google, signing in
asks for a six-digit code from an authenticator app, or one of ten one-time recovery codes.
Devices already signed in and script keys keep working. After each sign-in, until it is on,
the app offers it once, with "Not now" and "Don't ask again".

* **Turning it on** needs a sign-in from within the hour; it shows a QR code, confirms a code
  from it, and offers to sign out every other device. New recovery codes, turning it off,
  making a script key, and canceling a recovery need a current code. Settings keeps the
  recovery codes blurred until they are revealed.
* **Every way in asks:** a password (`/auth/password/sign-in`, and choosing one from an
  emailed link, which sets the new password only once the code is accepted), and GitHub,
  Google, or Apple, on the website and in the apps. Each gives a token in place of the key,
  which `POST /auth/two-factor` trades with a code for the key.
* **Each code works once**, and the last recovery code to sign in brings a new set. The
  secret is stored encrypted under `CREDENTIALS_ENCRYPTION_KEY` (without it, two-factor
  sign-in cannot be turned on), and recovery codes only as hashes.
* **Wrong codes are limited** to five a minute from one client address, five a waiting
  sign-in, and five in 15 minutes and 20 a day on one account, from anywhere. A limit lifts
  by itself when its window passes, and a recovery code still works past the account's
  limit, so guesses cannot lock the owner out.
* **Lost phone and codes:** after the password (or GitHub or Google), "Turn off two-factor
  sign-in by email" sends the account's address a link that works 24 hours later, for seven
  days, and a link that cancels it at once (`POST /auth/two-factor/recovery`,
  `/recovery/finish`, `/recovery/cancel`). Finishing turns two-factor sign-in off and revokes
  every key, script keys too. Someone with the password alone must also have the mailbox and
  wait a day while the owner is warned; any sign-in with a code, Settings (with a code), or
  any cancel link emailed for the request cancels it. A sign-in that began with an emailed
  password link, or with a GitHub or Google account not yet used with this PyQxel account,
  cannot ask for a recovery, so the mailbox alone is never enough: such a GitHub or Google
  account is added to the PyQxel account only once its sign-in is finished with a code. Asking is
  limited to three times a day an account and five an hour a client, and asking again does
  not restart the wait.
* **Notices:** the account's address is emailed when it is turned on or off, when a recovery
  code signs in, and when a recovery finishes. Whether or not two-factor sign-in is on, it is
  also emailed when a GitHub or Google account is first used to sign in to it.
* **The apps:** a sign-in the app starts in the browser (GitHub, Google) takes its code on
  the website in that browser, then hands the app its usual one-time `pyqxel://signin` code,
  so the v0.1.0 and v0.2.0 apps finish it unchanged. Their password sign-in cannot ask for a
  code: for an account with two-factor sign-in, it is refused with a message to update the
  app or continue with GitHub or Google. Newer apps ask for the code in the app.

### App versions

The apps send their version as `X-PyQxel-Version`. One older than the minimum
(`MIN_APP_VERSION`, 0.3.0), or a v0.1.0 or v0.2.0 app, which sends none and is known by its
origin, gets 426 asking to update; an unreadable version gets 400. The header is not trusted
for anything else. **Settings → Account → Signed-In Devices** shows the version each app last
used.

### Emails

Sign-in links, recovery emails, and refund requests are sent before the answer, so one that
fails is never reported as sent; the person is told to try again later or use GitHub or
Google. The daily count and the hour-long stop after a failure are described in
[setup](setup.md#signing-in-with-an-email-and-password).

## Your keys and your data

* **Your keys pay for your use.** Claude runs on your Anthropic key, and market data comes
  from your own Tiingo, FMP, EODHD, Finnhub, and Alpha Vantage keys, tried cheapest first for
  each kind of data ([data sources](data-sources.md)). Free plans are enough to start, and
  **Settings → Keys** shows what each key covers and what a missing one turns off.
* **Keys stay with you.** The browser keeps the keys and sends them with each request
  (`X-Anthropic-Key`, `X-Tiingo-Key`, `X-FMP-Key`, `X-EODHD-Key`, `X-Alpha-Vantage-Key`,
  `X-Finnhub-Key`); the server uses them for that request only and scrubs them from its logs.
  The only keys it stores are those of a user who turns on work that runs while the browser
  is closed (the nightly refresh, scheduled picks, automatic checks, or a list of picks or
  its prompt made in the background), encrypted, and deleted when it is turned off or, for
  work made in the background, when that work ends.
* **Your work and your data are yours.** Backtests, reports, reviews, and picks are seen only
  by the account that made them. Data fetched on your keys is cached under a hash of the key
  that fetched it, so it is never served to anyone else's; only public data (SEC filings,
  Treasury and Federal Reserve figures) and the shared screener, licensed for everyone, are
  shared.
* **Limits:** you can cap your own AI requests an hour and a day under **Settings →
  Spending**; every account may make 120 requests a minute (`RATE_LIMIT_PER_MINUTE`).
* **Deleting an account** removes everything it holds, under **Settings → Account** or with
  `DELETE /api/v1/me`.
* **Security:** pages run only the app's own scripts and talk only to its server. The apps
  keep keys in the iPhone's Keychain or a private file on the Mac, not web storage; the
  threat model is at the top of `web/src/lib/secureStorage.ts`. Deleting the iPhone app
  removes them; on a Mac, the file stays in
  `~/Library/Application Support/com.markaltcoding.pyqxel` until the person signs out or
  deletes that folder. **Signed-In Devices** lists every working sign-in and script key and
  revokes any of them.
* **Linked Accounts** lists the GitHub and Google accounts that can sign in to yours. Removing
  one signs out every device that signed in with it and refuses it until you allow it again
  there. It takes a code when two-factor sign-in is on, and your only way to sign in cannot be
  removed.
* **A script key is not you:** a key made for a script cannot make or revoke other keys, change
  linked accounts or billing, or delete the account, unless nothing else can sign in to it. It
  can always revoke itself.

## Paying for the nightly refresh

Using PyQxel is free. The one thing that costs its server real money is the
[nightly refresh](models.md#each-users-own-screener) of your own screener, which takes
minutes (the S&P 500) to five to eight hours (every US stock and ETF) on a free Finnhub
key, almost all of it waiting on Finnhub's limit a minute. The server does not wait with
it: every other minute it sends a minute's requests in a few seconds, stores the answers,
and stops, and a short job then finishes the refresh. It is paid for those seconds alone,
at Cloud Run's prices. The refresh also keeps the database awake while it runs (its
compute sleeps when nothing reads it), so each refresh pays its share of that time too,
from its start to the five minutes after its end that the database stays awake, split
with the refreshes running beside it: on Neon's Launch plan, about 2.7 cents an hour
alone. Measured in December 2026, a refresh of every US stock and ETF took about 5½ hours
on an ordinary night and 7½ on the weekly night that also reads the whole ETF list; its
Cloud Run time cost about 3 cents (5 cents on the weekly night) and the database's time
about 15 cents (20 cents), so about 18 to 25 cents a refresh in all, most of it the
database. A refresh of the S&P 500 alone takes minutes, so it costs a cent or two. Each
refresh also pays for the commands it sends the shared cache (Redis at Upstash), which are
counted as they are sent, once PyQxel pays for the cache: `CACHE_100K_COMMANDS_USD`, 0
while the free plan covers it. A refresh of everything sends about three a burst, 500 to
700 in all, or about a tenth of a cent at Upstash's $0.20 for 100,000. The job that
finishes a refresh and makes picks keeps its cache in memory, so it sends none. The
database's network transfer is not charged: the paid plan includes far more than PyQxel
uses. You pay what it costs, with nothing added, through Stripe, under **Settings →
Spending**:

* **Prepaid credit** ($5 to $500), bought by hand or **automatically**: a top-up can save its
  card, and the same credit is then bought whenever the credit falls below an amount you
  choose (at most once a day; a declined card turns this off and says why). Stripe's fees are
  passed on at cost. Usage subscriptions are no longer started; one started before still
  works until canceled.
* **No run goes past your credit.** Without a subscription, a refresh or a run of scheduled
  picks starts only when the credit covers what it is expected to cost, and one that reaches
  the credit is stopped there; the Screener, its Refresh Schedule tab, the picks schedule, and
  Billing warn first.
* **Claude's work is not billed by PyQxel:** Anthropic bills your API key, or your Claude plan
  for a prompt you paste into Claude yourself. Data providers bill their own paid plans.
* **Refunds, disputes, and tax:** the [terms of service](https://pyqxel-kha7vnmiiq-uc.a.run.app/terms) and
  [refund policy](https://pyqxel-kha7vnmiiq-uc.a.run.app/refunds) cover them; deleting an account refunds the credit left. Sales
  tax comes from Stripe Tax where PyQxel is registered, and payments from the EU and UK are
  not accepted.

Payments are made on the website; the App Store build shows billing without a way to pay.
Setting up Stripe for a deployment is in [setup](setup.md#google-cloud-run).

### What the rest costs PyQxel

Everything else (pages, reports, reviews, picks, backtests) runs on the web service, billed
only while it answers requests, and is not charged for. Measured over November 2026 from the
service's request logs, it held 5.5 request-hours in 28 days, within Cloud Run's free monthly
allowance of about 50 instance-hours (1 vCPU and 2 GiB, about 10 cents an hour beyond it). At
list price, a page's request costs about $0.00003, a stock report about $0.003, and a review
or list of picks waiting 30 minutes for data at most about $0.05; requests running together
share an instance, so they cost less. Outbound traffic was 24 MB a month, within the free
allowance. The nightly refresh's once-a-minute check is one of these requests: while no
refresh is in progress it reads only the cache, so the database can sleep, and its 43,200
requests a month fit in the free allowance, as its 43,200 cache commands do in the free
500,000 of Upstash's. Cloud Scheduler's fourth job, which sends it, costs about 10 cents a
month.
