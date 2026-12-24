# Local Setup and Deployment

For running PyQxel yourself and maintaining it. To use the hosted PyQxel, see
[Getting started](getting-started.md) instead.

* [Running PyQxel locally](#running-pyqxel-locally)
* [Docker and deployment](#docker-and-deployment), including [Google Cloud Run](#google-cloud-run)
  and signing in with [GitHub and Google](#signing-in-with-github-and-google) or
  [an email and password](#signing-in-with-an-email-and-password)
* [Publishing a release](#publishing-a-release)

## Running PyQxel locally

### Prerequisites

Python 3.14 and Node.js 24. Docker is optional.

### Installation

```bash
git clone https://github.com/MarkAltCoding/PyQxel.git && cd PyQxel
python3.14 -m venv venv && venv/bin/pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
cp .env.example .env
```

Settings in `.env` (all optional for a first run):

* `SEC_USER_AGENT`: your name and email, which the [SEC asks](https://www.sec.gov/os/accessing-edgar-data) of automated clients; it turns on financial statements and filing text from EDGAR.
* `CREDENTIALS_ENCRYPTION_KEY`: encrypts the keys of users who turn on the nightly refresh or scheduled picks, and two-factor sign-in's secrets (`python -m app.jobs.users generate-encryption-key`); without it, none of them can be turned on.
* `SCREENER_FMP_API_KEY`: a licensed FMP key for the shared screener every account sees.
* `DATABASE_URL`: Postgres (`postgresql+asyncpg://localhost/pyqxel`); SQLite in `data_cache/` otherwise. Migrations run at startup.
* `MIN_APP_VERSION`: the oldest app version served (0.3.0); older apps, and those before 0.3.0, which send no version, are asked to update. It never applies above the server's own version.
* `REDIS_URL`: optional; it shares the in-memory caches, and each Finnhub key's count of requests a minute, among instances, so they fetch less between them.
* Provider keys in `.env` (`ANTHROPIC_API_KEY`, `FINNHUB_API_KEY`, ...) are read only by tests marked `live` or `paid`: accounts always send their own.

### Run it

```bash
venv/bin/python -m app.jobs.users create you@example.com   # prints an API key to sign in with
venv/bin/uvicorn app.main:app --port 8000
cd web && npm ci && npm run dev                              # http://localhost:5173
```

The API's interactive docs are at `http://localhost:8000/docs`; every `/api/v1` request takes `Authorization: Bearer <key>`. AI reports stream as Server-Sent Events, and live quotes come over a WebSocket at `/api/v1/ws/quotes`.

### Checks

`scripts/check.sh` runs what CI runs: formatting, lint, types, and the Python and web tests, after regenerating the API schema and the frontend's types. `scripts/check.sh e2e` adds the browser tests. `pytest --live` also calls the real providers, and `--paid` makes two billed Claude requests.

## Docker and Deployment

### Docker Compose

```bash
docker compose up --build    # the API and web app at http://localhost:8000, with Postgres and Redis
```

The image runs unprivileged and holds no secrets.

### Health checks

`GET /health` answers whenever the process does. `GET /health/ready` also reports the database and Redis, and returns 503 only when the database cannot serve.

### Google Cloud Run

`deploy/cloud-run.sh` deploys to [Cloud Run](https://cloud.google.com/run), which bills only while requests run, with Postgres on [Neon](https://neon.com)'s free plan; a personal deployment fits in the free tiers. Secrets live in Google Secret Manager.

One-time setup:

1. Create a Google Cloud project with billing and a small budget alert, install the [gcloud CLI](https://cloud.google.com/sdk/docs/install), and `gcloud auth login`.
2. Store the secrets (each command reads the value you paste, then Ctrl-D):
   ```bash
   gcloud secrets create pyqxel-database-url --data-file=-       # Neon's pooled connection string
   gcloud secrets create pyqxel-screener-fmp-key --data-file=-   # optional: the shared screener's FMP key
   venv/bin/python -m app.jobs.users generate-encryption-key | \
     gcloud secrets create pyqxel-credentials-key --data-file=-  # for nightly refreshes and scheduled picks
   gcloud secrets create pyqxel-redis-url --data-file=-          # optional: an Upstash rediss:// URL
   ```
3. Optionally, [bill for nightly refreshes](accounts-and-billing.md#paying-for-the-nightly-refresh): with a Stripe restricted key, `STRIPE_SECRET_KEY=rk_... PUBLIC_URL=https://YOUR_URL venv/bin/python -m app.jobs.billing setup --webhook-url https://YOUR_URL/webhooks/stripe` makes the catalog and the webhook; store the key and the printed signing secret as `pyqxel-stripe-secret-key` and `pyqxel-stripe-webhook-secret`. Once the database is on a paid plan, deploy once with `DATABASE_CU_HOUR_USD` set to its price per compute-unit-hour (0.106 on Neon's Launch plan), and each refresh pays its share of the database's time too; later deploys keep it. In the same way, once Redis is on a paid plan, `CACHE_100K_COMMANDS_USD` (0.20 on Upstash's pay-as-you-go plan) has each refresh pay for the commands it sends.

Deploy, and redeploy after each change:

```bash
PROJECT_ID=YOUR_PROJECT_ID SEC_USER_AGENT="PyQxel you@example.com" deploy/cloud-run.sh
```

It deploys the service (1 CPU, 2 GiB, at most 2 instances; a revision takes traffic only once it is ready), the shared screener's weekday job (8:30 p.m. New York time, after after-hours trading ends), the nightly job that runs users' own refreshes when one is due, and a scheduler that keeps an instance warm. To roll back, send traffic to an earlier revision with `gcloud run services update-traffic`; a rollback does not undo a migration.

#### Signing in with GitHub and Google

Register an OAuth client with each, with the callback `https://YOUR_URL/api/v1/auth/github/callback` (or `/google/callback`) for each address Cloud Run serves the service at; Google's consent screen must be published. Store each client secret as `pyqxel-github-client-secret` or `pyqxel-google-client-secret`, and deploy once with `GITHUB_CLIENT_ID=... GOOGLE_CLIENT_ID=...`. The apps sign in through the system browser with the same clients.

Sign in with Apple is built but off. It needs a paid Apple Developer account: a Services ID with the return URL `https://YOUR_URL/api/v1/auth/apple/callback` and a Sign in with Apple key (`.p8`). Set `APPLE_SIGN_IN_ENABLED=true`, `APPLE_CLIENT_ID` (the Services ID), `APPLE_TEAM_ID`, `APPLE_KEY_ID`, and `APPLE_PRIVATE_KEY` (the key's text).

#### Signing in with an email and password

Accounts made with an email are proven by an emailed link, which is also where the password is chosen. Email goes out through Gmail with an app password:

```bash
gcloud secrets create pyqxel-smtp-password --data-file=-
SMTP_HOST=smtp.gmail.com SMTP_USERNAME=you@gmail.com EMAIL_FROM='PyQxel <you@gmail.com>' \
  PUBLIC_URL=https://YOUR_URL deploy/cloud-run.sh
```

Locally, `EMAIL_TO_CONSOLE=true` writes the emails to the server's log instead.

Gmail sends about 500 emails over any 24 hours. PyQxel counts every email in the database, shared by all instances, and stops emails someone asks for (sign-in links, recovery emails, refund requests) at 350 and every email at 450, so security notices still go out. When Gmail refuses PyQxel itself (its daily limit, a revoked app password, or no connection), email stops for an hour on every instance and each request says so, suggesting GitHub or Google; the error is logged.

## Publishing a release

From a clean `main`, with everything you want released pushed:

```bash
scripts/release.sh 0.2.0
```

Write that version's notes first, in `docs/releases/v0.2.0.md` (what changed since the last release); the script refuses to release without them. It sets the version in its one place, `web/package.json`, which the server, the web app, and `tauri.conf.json` read (and the Rust package's copy), commits, tags `v0.2.0`, and pushes. The tag starts the [Release workflow](../.github/workflows/release.yml), which builds the universal `.dmg` on a Mac runner and attaches it to a GitHub Release, along with the signed update (`PyQxel_universal.app.tar.gz`) and `latest.json`, which name the version and carry its notes, also the release's description. Installed Mac apps read `latest.json` from the latest release and offer the update. Developing between releases needs none of this: commits to `main` reach the website at the next deploy and the apps only when you release.

Updates are signed with a key of PyQxel's own (not Apple's): apps accept only updates signed by it, checked against the public key in `tauri.conf.json`. The private key and its password live in the repository's Actions secrets `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`, and in `~/.tauri/` on the machine that made them; keep a copy in a password manager, since an app can only be updated by the key it was built with. Without the secrets, the release has the `.dmg` alone and apps are not offered it. To make a new key: `npx tauri signer generate -w ~/.tauri/pyqxel-updater.key` (in `web/`), then put its `.pub` contents in `plugins.updater.pubkey` (apps built before then need the next version installed by hand).

To try a build without publishing, run the workflow by hand from the Actions tab; its `.dmg` is kept with the run.
