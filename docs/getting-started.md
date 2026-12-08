# Getting Started

PyQxel works the same on the [website](https://pyqxel-kha7vnmiiq-uc.a.run.app) and in the
[Mac and iPhone apps](install.md). This page covers your first visit and where everything is.

## 1. Sign in

Sign in with GitHub, Google, or an email and password. Every way in that uses the same
email reaches the same account, on every device. Once you're in, PyQxel offers two-factor
sign-in, an extra code from an authenticator app; you can turn it on any time under
**Settings → Account**. [More on accounts](accounts-and-billing.md#accounts).

## 2. Add your keys

PyQxel fetches market data and asks Claude on your own keys, so each provider bills you for
your own use, and free plans are enough to start. Add them under **Settings → Keys**, which
shows what each key turns on and what is still off.

| Key | Free plan? | What it adds |
| --- | --- | --- |
| [Tiingo](https://www.tiingo.com) | Yes | Price history: charts, volatility, risk models, backtests, and portfolio tools |
| [Finnhub](https://finnhub.io) | Yes | News, analysts' ratings, earnings, insider trades, key metrics, the Markets calendar, and your own screener |
| [Anthropic](https://console.anthropic.com) | Pay as you go | Claude's reports, reviews, and picks, written in the app |
| FMP, EODHD, Alpha Vantage | Yes | More of the same data, used when the keys above cannot serve it |

**No Anthropic key?** Every AI report offers **Use Claude outside the app**: it gives you the
exact prompt to paste into your own Claude plan (claude.ai, for instance), at no API cost,
and saves the answer you paste back.

Keys stay in your browser or app and go with each request; the server does not keep them
unless you turn on work that runs while you're away, such as the nightly screener refresh.
[Which provider serves what](data-sources.md).

## 3. Find your way around

The main pages are along the top (on a phone, along the bottom). Pages with a lot on them are
split into tabs under their title.

| Page | Tabs | What it's for |
| --- | --- | --- |
| **Stock** (search any ticker) | Overview · Risk · News and Signals · AI Report | One stock or fund: price, figures, peers, risk models, news, and Claude's report |
| **Markets** | | Fed meetings, earnings, IPOs, holidays, and market news |
| **Portfolio** | Holdings · Risk · AI Review | Your holdings, simulated outcomes, and Claude's review with orders to rebalance |
| **Backtest** | Single Ticker (or Two) · Across Tickers | How a trading rule, or your own code, would have done |
| **Screener** | Screen · Refresh Schedule | Filter stocks and ETFs, and set when your own screener is rebuilt |
| **Picks** | Your Picks · Make New Picks | Claude's picks from your screener, and how each list has done |
| **Settings** | Keys · Spending · Account | Keys, billing and AI limits, sign-in security |

A few things work the same everywhere:

* **The "i" beside a figure** explains it: what it measures, what's a good or worrying value,
  and any catch.
* **Minimize a card** with the arrow in its corner when you don't need it for now; click it
  anywhere to bring it back. PyQxel remembers this for your account.
* **Pages that would spend your keys' requests ask first**, saying how many each key would
  use. You can turn this off in Settings.
* **Your work is saved**: reports, reviews, simulations, backtests, and picks are kept for
  your account, and each card lists the saved ones.

## 4. What costs money

Using PyQxel is free. Your providers bill their own paid plans, and Anthropic bills your key
for Claude's work in the app. The one charge from PyQxel is the optional **nightly refresh**
of your own screener, paid at cost from prepaid credit: about a cent a night for the S&P 500,
up to about 20 cents for every US stock and ETF.
[Billing](accounts-and-billing.md#paying-for-the-nightly-refresh).
