# PyQxel

**Investment research for choosing what to buy, with Claude doing the reading.**

### ▶ Use it on the web: **[pyqxel-kha7vnmiiq-uc.a.run.app](https://pyqxel-kha7vnmiiq-uc.a.run.app)**

PyQxel runs in any browser, and as an app for [Mac](docs/install.md#mac-download-it) and
[iPhone](docs/install.md#iphone), all signed in to the same account. It is free to use: you
bring your own data and Anthropic keys, and free plans are enough to start. PyQxel is not
investment advice.

**Author:** Mark Altreuter ([@MarkAltCoding](https://github.com/MarkAltCoding)), University of Illinois Urbana-Champaign, B.S. Computer Science

## Get started

1. **Sign in** on the website with GitHub, Google, or an email and password.
2. **Add a free key or two** in Settings: Tiingo for prices and Finnhub for news and company
   data cover most of the app. Add an Anthropic key for Claude, or skip it and paste
   Claude's prompts into your own Claude plan.
3. **Look up a stock**, or add your holdings on the Portfolio page.

[Getting started](docs/getting-started.md) walks through it, page by page.

## What it does

* **[Stock pages](docs/models.md#stock-pages)**: price, risk, fundamentals, news, analysts,
  insiders, and peers, with an AI research report.
* **[Portfolio](docs/models.md#portfolio)**: up to five portfolios, simulated outcomes, how
  the holdings move together, and an AI review that writes the orders to rebalance.
* **[Screener](docs/models.md#stock-screener)**: filter US stocks and ETFs, from your own
  universe refreshed nightly on your keys.
* **[Claude's Picks](docs/models.md#claudes-picks)**: what Claude would buy for the holding
  period you choose, with the orders to place and a record of how each list did.
* **[Backtesting](docs/models.md#backtesting)**: built-in strategies, or your own in Python
  or C++, run in your browser.
* **[Markets](docs/models.md#markets)**: Fed meetings, earnings, IPOs, holidays, and news.

Every figure and chart has an "i" that explains it for a beginner.

## Documentation

**Using PyQxel**

| | |
| --- | --- |
| [Getting started](docs/getting-started.md) | Signing in, which keys to add, and finding your way around |
| [Installing the app](docs/install.md) | Mac and iPhone, and updates |
| [Features and models](docs/models.md) | How each feature works, and what Claude is given |
| [Accounts, privacy, and billing](docs/accounts-and-billing.md) | Signing in, two-factor sign-in, your keys and data, and paying for the nightly refresh |
| [Data sources](docs/data-sources.md) | Which provider serves what, on free and paid plans |

**Running and developing PyQxel**

| | |
| --- | --- |
| [Local setup and deployment](docs/setup.md) | Running it yourself, deploying to Google Cloud Run, and publishing a release |
| [App Store](docs/app-store.md) | What is ready for submission |
| [Release notes](docs/releases/) | What changed in each version |

## Built with

Python 3.14 and FastAPI, with pandas, statsmodels, and `arch` for the models; React and TypeScript; Claude through the Anthropic SDK; Tauri for the Mac and iPhone apps; Postgres on Neon, on Google Cloud Run.

## License

Copyright (c) 2026 Mark Altreuter. All rights reserved. See [`LICENSE`](LICENSE).

The code is public so that it can be read and evaluated, not reused. You may view it, use a PyQxel instance I host through your own account, and build the iPhone app from the unmodified code onto your own iPhone for your own use with that account, as [Installing the app](docs/install.md#iphone) describes. Otherwise, you may not copy, modify, distribute, deploy or otherwise use the code, in whole or in part, without my written permission, which may require attribution and payment. To ask, contact me through [GitHub](https://github.com/MarkAltCoding).
