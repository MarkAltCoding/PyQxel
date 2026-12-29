import { useEffect, useState, type FormEvent } from 'react'
import { APP_VERSION } from '../lib/appVersion'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  deleteAccount,
  deleteStoredPrices,
  getAccount,
  getUsage,
  updateAdminSettings,
  updateLimits,
} from '../api/endpoints'
import type {
  Account,
  AdminSettings,
  AdminSettingsUpdate,
  NightlyRefreshStatus,
  ProviderUsage,
  UsageResponse,
} from '../api/types'
import { useAuth } from '../auth/useAuth'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { ErrorNotice, Notice } from '../components/Notice'
import { Stat } from '../components/Stat'
import { listed, shortDate } from '../lib/format'
import {
  coverage,
  DATA_FEATURES,
  DATA_PROVIDER_NAMES,
  hasKey,
  type DataProvider,
  stepText,
} from '../lib/keyCoverage'
import { InfoTip } from '../components/InfoTip'
import { ReadMore } from '../components/ReadMore'
import { BillingCard } from '../components/BillingCard'
import { LinkedAccountsCard } from '../components/LinkedAccountsCard'
import { SignInsCard } from '../components/SignInsCard'
import { TwoFactorCard } from '../components/TwoFactorCard'
import { NIGHTLY_QUERY_KEY, resyncNightlyKeys } from '../lib/nightlyRefresh'
import { setProviderKey, type ProviderName } from '../lib/providerKeys'
import { KeyFeatures } from '../components/KeyFeatures'
import { KeyUsage } from '../components/KeyUsage'
import {
  ASKING_PAGES,
  bytes,
  keepReportedPlans,
  loadsWithoutAsking,
  planQuery,
  setLoadsWithoutAsking,
  setStoredPlan,
  storedPlans,
  USAGE_QUERY_KEY,
  type AskingPage,
} from '../lib/usage'
import { KeyField } from '../components/KeyField'
import { CardSkeleton } from '../components/PageSkeleton'
import { Card } from '../components/Card'

type ProviderAccount = ProviderName

interface ProviderInfo {
  name: string
  account: ProviderAccount
  about: string
  /** Where to sign up for a key. */
  signUp: string
  /** What the free plan gives. */
  free: string
  /** What is lost without this key, given the account's other keys; null when nothing is. */
  without: (account: Account) => string | null
}

const has = (account: Account, provider: ProviderAccount) => Boolean(account[provider]?.configured)

/** The user's price-history keys other than ``except``, by name. */
const otherPriceKeys = (account: Account, except: DataProvider) =>
  (['tiingo', 'fmp', 'eodhd', 'alpha_vantage'] as const)
    .filter((provider) => provider !== except && hasKey(account, provider))
    .map((provider) => DATA_PROVIDER_NAMES[provider])

const PROVIDERS: ProviderInfo[] = [
  {
    name: 'Anthropic',
    account: 'anthropic',
    about: 'Claude’s reports, portfolio reviews, picks, and coding assistant, billed to this key.',
    signUp: 'https://console.anthropic.com/settings/keys',
    free: 'none; pay as you go, from a few cents for a short report to dollars for picks with a long wait. Your own Claude plan, through “Use Claude outside the app”, costs nothing extra.',
    without: () =>
      'Claude writes nothing inside the app, but this key is not required: every AI feature (reports, reviews, picks, and the coding assistant) also works through “Use Claude outside the app”, which gives the same prompt for your own Claude plan. That is recommended for large prompts anyway, since it costs no API credit.',
  },
  {
    name: 'Tiingo',
    account: 'tiingo',
    about:
      'Price history for US stocks, ETFs, and funds (30+ years, adjusted), intraday charts, and live US quotes.',
    signUp: 'https://www.tiingo.com/account/api/token',
    free: 'enough for most people: 500 symbols a month, 50 requests an hour.',
    without: (account) => {
      const others = otherPriceKeys(account, 'tiingo')
      return others.length
        ? `US price history comes from ${listed(others)}, which on free plans cover less: see what works above. Intraday charts need a paid key.`
        : 'No US price history, which charts, backtests, portfolio tools, and AI reports need, unless you add another price key. A free Tiingo key is the simplest.'
    },
  },
  {
    name: 'Financial Modeling Prep',
    account: 'fmp',
    about:
      'Company profiles (sector, industry, market cap), quotes, and, on paid plans, price history.',
    signUp: 'https://site.financialmodelingprep.com/developer/docs',
    free: '250 requests a day; prices for a sample of large US stocks only.',
    without: (account) => {
      return has(account, 'finnhub')
        ? 'Sectors come from your other keys where they can: Finnhub gives industries and market caps, and Tiingo sectors for the Dow 30 only.'
        : 'No sector names or market caps for most stocks unless Finnhub or a paid key gives them.'
    },
  },
  {
    name: 'EODHD',
    account: 'eodhd',
    about:
      'Index history such as the S&P 500, listings outside the US, and quotes on every exchange.',
    signUp: 'https://eodhd.com/register',
    free: 'the last year of prices, 20 requests a day. Its $19.99 Historian plan gives 30+ years.',
    without: () =>
      'No index history, and no prices for listings outside the US, unless another key covers them: see what works above.',
  },
  {
    name: 'Alpha Vantage',
    account: 'alpha_vantage',
    about:
      'Fills gaps: prices, company details, and financial statement items the other sources lack.',
    signUp: 'https://www.alphavantage.co/support/#api-key',
    free: '25 requests a day, each answer reused for up to a day.',
    without: (account) =>
      has(account, 'fmp')
        ? "No backup when FMP fails or your FMP plan doesn't cover a stock, and financial statement items SEC filings leave out stay empty."
        : "Financial statement items SEC filings leave out stay empty, and there's no second source of price history.",
  },
  {
    name: 'Finnhub',
    account: 'finnhub',
    about:
      'News, analyst ratings, earnings, insider trades, key metrics, lobbying, contracts, and patents for stocks; market news and the calendar on Markets; and live US quotes.',
    signUp: 'https://finnhub.io/register',
    free: 'enough: 60 requests a minute, US stocks.',
    without: (account) =>
      `No lobbying, contracts, or patents anywhere in PyQxel. News, analyst ratings, earnings, insider trades, key metrics, and the Markets calendar's earnings and IPOs come only from what your other keys' plans give: see what works above.${has(account, 'fmp') ? " Live quotes use your FMP plan's daily allowance instead." : ''}`,
  },
]

interface Feature {
  name: string
  works: (account: Account) => boolean
  /** Whether the user's keys give some of it, when they do not give all of it. */
  partly?: (account: Account) => boolean
  needs: string
}

/** Whether the user has any of `providers`' keys. */
const hasAny = (account: Account, providers: ProviderAccount[]) =>
  providers.some((provider) => has(account, provider))

const hasPrices = (account: Account) =>
  (['tiingo', 'fmp', 'eodhd', 'alpha_vantage'] as const).some((provider) =>
    hasKey(account, provider),
  )

const FEATURES: Feature[] = [
  {
    name: 'Price charts, volatility, factor exposures, backtests, and portfolio tools',
    works: hasPrices,
    needs:
      'a price key: Tiingo (free) is the simplest, or Financial Modeling Prep, EODHD, or Alpha Vantage',
  },
  {
    name: 'Live quotes and company profiles',
    works: (account) => hasPrices(account) || has(account, 'finnhub'),
    needs: 'a Finnhub or Tiingo key (both free), or another price key',
  },
  {
    name: 'AI research reports, portfolio reviews, and Claude’s Picks, written in the app',
    works: (account) => has(account, 'anthropic') && hasPrices(account),
    needs:
      'an Anthropic key, and a price key (Tiingo is free). No Anthropic key? “Use Claude outside the app” gives the same prompt for your own Claude plan, at no API cost',
  },
  {
    name: 'AI coding assistant for custom strategies, in the app',
    works: (account) => has(account, 'anthropic'),
    needs: 'an Anthropic key, or use “Use Claude outside the app” with your own Claude plan',
  },
  {
    name: 'News, analyst ratings, earnings, insider trades, and key metrics',
    works: (account) => has(account, 'finnhub'),
    partly: (account) => hasAny(account, ['fmp', 'eodhd', 'alpha_vantage']),
    needs: 'a Finnhub key (free) for every US company',
  },
  {
    name: 'Lobbying, government contracts, patents, and recent SEC filings',
    works: (account) => has(account, 'finnhub'),
    needs: 'a Finnhub key',
  },
  {
    name: 'Market news, and earnings and IPOs on the Markets calendar',
    works: (account) => has(account, 'finnhub'),
    partly: (account) => hasAny(account, ['fmp', 'eodhd', 'alpha_vantage']),
    needs: 'a Finnhub key (free; Fed meetings and holidays show without one)',
  },
  {
    name: 'Financial statements and valuation',
    works: (account) => account.sec_filings || has(account, 'finnhub'),
    needs: 'the server owner to set SEC_USER_AGENT, or a Finnhub key',
  },
  {
    name: 'SEC filing text (Risk Factors and MD&A) in AI reports',
    works: (account) => account.sec_filings,
    needs: 'the server owner to set SEC_USER_AGENT; no key of yours',
  },
]

export function SettingsPage() {
  const queryClient = useQueryClient()
  const account = useQuery({ queryKey: ['account'], queryFn: () => getAccount() })
  const [plans, setPlans] = useState(storedPlans)
  const usage = useQuery({
    queryKey: [USAGE_QUERY_KEY, plans],
    queryFn: () => getUsage(planQuery(plans)),
    enabled: account.data !== undefined,
  })
  const reported = usage.data?.providers
  useEffect(() => {
    if (reported) keepReportedPlans(reported)
  }, [reported])
  const choosePlan = (provider: string, plan: string) => {
    setStoredPlan(provider, plan)
    setPlans(storedPlans())
  }
  const reportOf = (provider: ProviderName): ProviderUsage | undefined =>
    usage.data?.providers.find((report) => report.provider === provider)
  const onSaved = (data: Account) => {
    queryClient.setQueryData(['account'], data)
    // Data and reports depend on the settings; refetch what was loaded with the old ones.
    void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== 'account' })
  }
  // The account reports the keys each request carries, so it is refetched too. A nightly
  // refresh the user opted in to gets the changed keys, so its stored copy matches.
  const onKeysChanged = () => {
    const nightly = queryClient.getQueryData<NightlyRefreshStatus>(NIGHTLY_QUERY_KEY)
    void resyncNightlyKeys(nightly)
      .catch(() => undefined)
      .finally(() => void queryClient.invalidateQueries())
  }

  const { pathname, search, hash } = useLocation()
  const navigate = useNavigate()
  const tab = tabOf(pathname)
  // A link to a card on another tab (/settings#billing, from Stripe or an older version),
  // or Stripe's return to /settings?billing=…, moves to the tab that holds it.
  useEffect(() => {
    const wanted = new URLSearchParams(search).has('billing') ? 'billing' : CARD_TABS[hash.slice(1)]
    if (wanted !== undefined && wanted !== tab)
      void navigate(`${TAB_PATHS[wanted]}${search}${hash}`, { replace: true })
  }, [tab, search, hash, navigate])
  const data = account.data

  return (
    <div className="stack">
      <header className="page-header">
        <div>
          <h1>Settings</h1>
          <div className="subtitle">
            {data ? `${data.email} · member since ${shortDate(data.created_at)}` : 'Your account'}
          </div>
        </div>
        <nav className="subtabs" aria-label="Settings pages">
          <NavLink to="/settings" end>
            Keys
          </NavLink>
          <NavLink to="/settings/billing">Spending</NavLink>
          <NavLink to="/settings/account">Account</NavLink>
        </nav>
      </header>
      {account.error !== null && <ErrorNotice error={account.error} />}
      {account.isLoading && <CardSkeleton />}
      {data && tab === 'keys' && (
        <>
          <FeatureSummary account={data} />
          <Card title="Provider Keys" id="provider-keys" className="card stack" style={{ gap: 16 }}>
            <div>
              <h2>Provider Keys</h2>
              <ReadMore more="They go with each of your requests and are never stored on PyQxel’s server, so no one else, not even whoever runs PyQxel, can read them, unless you turn on the nightly screener refresh. Add them on each device you use; signing out, or this sign-in being revoked or expiring, removes them from this browser.">
                Each key pays its provider for your own use, and stays in this browser.
              </ReadMore>
            </div>
            {PROVIDERS.map((provider) => (
              <KeyForm
                key={provider.account}
                provider={provider}
                account={data}
                onChanged={onKeysChanged}
                report={reportOf(provider.account)}
                onPlan={(plan) => choosePlan(provider.account, plan)}
              />
            ))}
            {usage.error !== null && <ErrorNotice error={usage.error} />}
          </Card>
          <DataCoverage account={data} />
          <UsageSettings usage={usage.data} />
          <section id="nightly-refresh" className="card link-card">
            <div>
              <h2>Nightly Screener Refresh</h2>
              <p className="subtitle">
                Rebuilds your own screener from your keys each night. It is set up on the Screener’s
                Refresh Schedule tab and paid for under <Link to="/settings/billing">Billing</Link>.
              </p>
            </div>
            <Link className="button" to="/screener/refresh">
              Open Refresh Schedule
            </Link>
          </section>
        </>
      )}
      {data && tab === 'billing' && (
        <>
          <BillingCard />
          <LimitsForm account={data} onSaved={onSaved} />
          {data.admin && <AdminSettingsForm admin={data.admin} onSaved={onSaved} />}
        </>
      )}
      {data && tab === 'account' && (
        <>
          <TwoFactorCard />
          <SignInsCard />
          <LinkedAccountsCard />
          <DeleteAccount email={data.email} />
          <AppVersion server={data.server_version} />
        </>
      )}
    </div>
  )
}

/** The page's tabs: keys and what they cover, what is paid and spent, and the account's
 * security. Each is a child route of /settings, so moving between them keeps the page. */
type SettingsTab = 'keys' | 'billing' | 'account'

const TAB_PATHS: Record<SettingsTab, string> = {
  keys: '/settings',
  billing: '/settings/billing',
  account: '/settings/account',
}

function tabOf(pathname: string): SettingsTab {
  const path = pathname.replace(/\/+$/, '')
  return path === TAB_PATHS.billing ? 'billing' : path === TAB_PATHS.account ? 'account' : 'keys'
}

/** Which tab holds each card, so a link to a card (…#billing) finds it wherever it is. */
const CARD_TABS: Record<string, SettingsTab> = {
  'key-coverage': 'keys',
  'provider-keys': 'keys',
  'data-coverage': 'keys',
  'plan-usage': 'keys',
  'nightly-refresh': 'keys',
  billing: 'billing',
  'ai-limits': 'billing',
  admin: 'billing',
  'two-factor': 'account',
  'linked-accounts': 'account',
  'sign-ins': 'account',
  'delete-account': 'account',
}

function FeatureSummary({ account }: { account: Account }) {
  const missing = FEATURES.filter((feature) => !feature.works(account))
  return (
    <Card
      title="What Works With Your Keys"
      id="key-coverage"
      className="card stack"
      style={{ gap: 12 }}
    >
      <div>
        <h2>What Works With Your Keys</h2>
        <p className="subtitle" style={{ color: 'var(--text-secondary)', marginTop: 2 }}>
          {missing.length === 0
            ? 'Everything is available.'
            : 'PyQxel works with any of the keys below; each one you add turns more on.'}
        </p>
      </div>
      <ul className="feature-list">
        {FEATURES.map((feature) => {
          const works = feature.works(account)
          const partly = !works && (feature.partly?.(account) ?? false)
          return (
            <li key={feature.name}>
              <span className={`badge ${works ? 'good' : 'warning'}`}>
                {works ? '✓ On' : partly ? '◐ Partly' : '! Off'}
              </span>
              <span>
                {feature.name}
                {!works && (
                  <span className="feature-needs">
                    {' '}
                    · {partly ? 'all of it with' : 'needs'} {feature.needs}
                  </span>
                )}
              </span>
            </li>
          )
        })}
      </ul>
    </Card>
  )
}

const LEVELS = {
  full: { label: '✓ Covered', tone: 'good' },
  fallback: { label: '✓ Covered', tone: 'good' },
  partial: { label: '◐ Partly', tone: 'warning' },
  none: { label: '! Off', tone: 'warning' },
} as const

/** For each kind of market data: which of the user's keys give it, and the cheapest key
 * that would add more. */
function DataCoverage({ account }: { account: Account }) {
  return (
    <Card
      title="Market Data, by Kind"
      id="data-coverage"
      className="card stack"
      style={{ gap: 12 }}
    >
      <div>
        <div className="heading-with-info">
          <h2>Market Data, by Kind</h2>
          <InfoTip topic="dataCoverage" />
        </div>
        <p className="subtitle" style={{ color: 'var(--text-secondary)', marginTop: 2 }}>
          Where each kind of data comes from, cheapest key first, assuming free plans.
        </p>
      </div>
      <ul className="coverage-list">
        {DATA_FEATURES.map((feature) => {
          const { level, from, next } = coverage(feature, account)
          return (
            <li key={feature.id}>
              {/* One line a kind, opened for where it comes from and what would add more. */}
              <details>
                <summary className="coverage-head">
                  <span className={`badge ${LEVELS[level].tone}`}>{LEVELS[level].label}</span>
                  <strong>{feature.name}</strong>
                  {from.length > 0 && (
                    <span className="muted">
                      {' '}
                      from {listed(from.map((step) => DATA_PROVIDER_NAMES[step.provider]))}
                    </span>
                  )}
                </summary>
                {from.length > 0 ? (
                  <ul className="coverage-sources">
                    {from.map((step) => {
                      const text = stepText(step)
                      return (
                        <li key={step.provider}>
                          <strong>{DATA_PROVIDER_NAMES[step.provider]}</strong>: {text.main}
                          {text.paid && <span className="muted"> · paid: {text.paid}</span>}
                        </li>
                      )
                    })}
                  </ul>
                ) : (
                  <p className="muted">None of your keys covers it.</p>
                )}
                {next && (
                  <p className="coverage-next">
                    Add {/^[AEIOU]/.test(DATA_PROVIDER_NAMES[next.provider]) ? 'an' : 'a'}{' '}
                    {DATA_PROVIDER_NAMES[next.provider]} key:{' '}
                    {next.free ? `its free plan gives ${next.free}` : 'it needs a paid plan'}
                    {next.paid ? `; paid, ${next.paid}` : ''}.
                  </p>
                )}
              </details>
            </li>
          )
        })}
      </ul>
    </Card>
  )
}

function KeyForm({
  provider,
  account,
  onChanged,
  report,
  onPlan,
}: {
  provider: ProviderInfo
  account: Account
  onChanged: () => void
  /** The key's plan usage, once read. */
  report?: ProviderUsage
  onPlan: (plan: string) => void
}) {
  // A server from before a provider was added sends nothing for it: no key was added.
  const current = account[provider.account] ?? { configured: false, hint: null }
  const lost = current.configured ? null : provider.without(account)
  const [value, setValue] = useState('')
  const save = (key: string | null) => {
    setProviderKey(provider.account, key)
    setValue('')
    onChanged()
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (value.trim()) save(value.trim())
  }
  return (
    <form onSubmit={submit} className="stack" style={{ gap: 8 }}>
      <div className="filter-row" style={{ alignItems: 'center' }}>
        <h3>{provider.name}</h3>
        {current.configured ? (
          <span className="badge good">✓ In this browser · ends {current.hint}</span>
        ) : (
          <span className="badge warning">! Not set</span>
        )}
      </div>
      <p className="key-about">
        {provider.about}{' '}
        <a href={provider.signUp} target="_blank" rel="noopener noreferrer">
          Get a key
        </a>
      </p>
      <p className="key-plan">
        <strong>Free plan:</strong> {provider.free}
      </p>
      {lost && (
        <p className="key-without">
          <strong>Without it:</strong> {lost}
        </p>
      )}
      <div className="filter-row">
        {/* At least 200px, so on a phone the buttons move below a field wide enough to
            show its whole placeholder. */}
        <label className="field" style={{ flex: '1 1 200px', maxWidth: 420 }}>
          <span className="visually-hidden">{provider.name} API key</span>
          <KeyField
            name={`${provider.account.replaceAll('_', '-')}-key`}
            placeholder={current.configured ? 'Paste a new key' : 'Paste your key'}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        </label>
        <button type="submit" className="button primary" disabled={!value.trim()}>
          Save
        </button>
        {current.configured && (
          <button type="button" className="button ghost danger" onClick={() => save(null)}>
            Remove
          </button>
        )}
      </div>
      {current.configured && report && <KeyUsage report={report} onPlan={onPlan} />}
      {current.configured && <KeyFeatures provider={provider.account} name={provider.name} />}
    </form>
  )
}

/** Which pages ask before calling providers, and the prices PyQxel keeps for the user. */
function UsageSettings({ usage }: { usage: UsageResponse | undefined }) {
  const queryClient = useQueryClient()
  const [, setChanged] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const remove = useMutation({
    mutationFn: deleteStoredPrices,
    onSuccess: () => {
      setConfirming(false)
      void queryClient.invalidateQueries({ queryKey: [USAGE_QUERY_KEY] })
    },
  })
  const stored = usage?.stored_prices
  const pages = Object.keys(ASKING_PAGES) as AskingPage[]
  const asking = pages.filter((page) => !loadsWithoutAsking(page)).length
  return (
    <Card
      title="What Spends Your Plans’ Limits"
      id="plan-usage"
      className="card stack"
      style={{ gap: 14 }}
    >
      <div>
        <div className="heading-with-info">
          <h2>What Spends Your Plans’ Limits</h2>
          <InfoTip topic="loadEstimate" />
        </div>
        <ReadMore more="Each says about how many requests every key would spend. Turn the warning off to load every page without asking, or untick one page to load just that one.">
          Pages that spend your keys’ requests as soon as they open ask first.
        </ReadMore>
      </div>
      <label className="filter-row" style={{ alignItems: 'center', gap: 10, flexWrap: 'nowrap' }}>
        <input
          type="checkbox"
          checked={asking === pages.length}
          ref={(box) => {
            // Some pages ask and some do not: neither on nor off, and a click turns all on.
            if (box) box.indeterminate = asking > 0 && asking < pages.length
          }}
          onChange={(event) => {
            for (const page of pages) setLoadsWithoutAsking(page, !event.target.checked)
            setChanged((count) => count + 1)
          }}
        />
        <strong>Warn me before a page spends my keys’ requests</strong>
      </label>
      <div className="stack" style={{ gap: 6, paddingLeft: 24 }}>
        {pages.map((page) => (
          <label key={page} className="filter-row" style={{ alignItems: 'center', gap: 10 }}>
            <input
              type="checkbox"
              checked={!loadsWithoutAsking(page)}
              onChange={(event) => {
                setLoadsWithoutAsking(page, !event.target.checked)
                setChanged((count) => count + 1)
              }}
            />
            <span>Ask before loading {ASKING_PAGES[page]}</span>
          </label>
        ))}
      </div>
      {/* Its own small row, apart from the warnings above. */}
      <div className="filter-row stored-prices-row" style={{ alignItems: 'center' }}>
        <span className="heading-with-info">
          <span>
            <strong>Stored prices:</strong>{' '}
            {stored
              ? `${stored.symbols.toLocaleString('en-US')} symbols, ${bytes(stored.bytes)}`
              : '–'}
          </span>
          <InfoTip topic="storedPrices" />
        </span>
        {stored && stored.histories > 0 && (
          <button
            type="button"
            className="button ghost danger small"
            onClick={() => setConfirming(true)}
          >
            Delete stored prices
          </button>
        )}
      </div>
      {confirming && (
        <ConfirmDialog
          title="Delete your stored prices?"
          confirmLabel="Delete them"
          busy={remove.isPending}
          onConfirm={() => remove.mutate()}
          onCancel={() => setConfirming(false)}
        >
          Pages and backtests will fetch prices again on your keys, spending a request for each
          symbol.
        </ConfirmDialog>
      )}
      {remove.error !== null && <ErrorNotice error={remove.error} />}
    </Card>
  )
}

function LimitsForm({ account, onSaved }: { account: Account; onSaved: (a: Account) => void }) {
  const [hour, setHour] = useState(String(account.limits.ai_requests_per_hour ?? ''))
  const [day, setDay] = useState(String(account.limits.ai_requests_per_day ?? ''))
  const limitsChanged =
    hour.trim() !== String(account.limits.ai_requests_per_hour ?? '') ||
    day.trim() !== String(account.limits.ai_requests_per_day ?? '')
  const save = useMutation({
    mutationFn: () =>
      updateLimits({
        ai_requests_per_hour: hour.trim() ? Number(hour) : null,
        ai_requests_per_day: day.trim() ? Number(day) : null,
      }),
    onSuccess: onSaved,
  })
  return (
    <Card
      as="form"
      title="AI Spending Limits"
      id="ai-limits"
      className="card stack"
      style={{ gap: 14 }}
      onSubmit={(event) => {
        event.preventDefault()
        save.mutate()
      }}
    >
      <div>
        <h2>AI Spending Limits</h2>
        <p className="subtitle" style={{ color: 'var(--text-secondary)', marginTop: 2 }}>
          Caps on new AI requests: reports, portfolio reviews, and assistant answers. Leave blank
          for no cap; reused reports are free and not counted.
        </p>
      </div>
      <div className="stats">
        <Stat
          info="aiRequestsHour"
          label="AI requests, last hour"
          value={account.usage.last_hour}
        />
        <Stat info="aiRequestsDay" label="AI requests, last day" value={account.usage.last_day} />
        <Stat
          info="requestsPerMinute"
          label="All requests a minute"
          value={account.rate_limit_per_minute.toLocaleString('en-US')}
          detail="Any request to PyQxel; set by the server"
        />
      </div>
      <div className="filter-row">
        <label className="field" style={{ width: 160 }}>
          <span>Per hour</span>
          <input
            type="number"
            min={1}
            placeholder="No cap"
            value={hour}
            onChange={(e) => setHour(e.target.value)}
          />
        </label>
        <label className="field" style={{ width: 160 }}>
          <span>Per day</span>
          <input
            type="number"
            min={1}
            placeholder="No cap"
            value={day}
            onChange={(e) => setDay(e.target.value)}
          />
        </label>
        <button
          type="submit"
          className="button primary"
          disabled={save.isPending || !limitsChanged}
        >
          Save limits
        </button>
      </div>
      {save.isSuccess && <Notice>Limits saved.</Notice>}
      {save.error !== null && <ErrorNotice error={save.error} />}
    </Card>
  )
}

/** Shown only to the account ADMIN_EMAIL names; the server refuses everyone else. */
function AdminSettingsForm({
  admin,
  onSaved,
}: {
  admin: AdminSettings
  onSaved: (account: Account) => void
}) {
  const save = useMutation({
    mutationFn: (changes: AdminSettingsUpdate) => updateAdminSettings(changes),
    onSuccess: onSaved,
  })
  return (
    <Card title="Admin Settings" id="admin" className="card stack" style={{ gap: 14 }}>
      <div>
        <h2>Admin Settings</h2>
        <p className="subtitle" style={{ color: 'var(--text-secondary)', marginTop: 2 }}>
          Only your account sees these.
        </p>
      </div>
      <AdminSwitch
        label="Use data sources not cleared for a paid product, for my own requests"
        on={admin.own_restricted_sources || admin.restricted_sources}
        disabled={save.isPending || admin.restricted_sources}
        onChange={(on) => save.mutate({ own_restricted_sources: on })}
      />
      <AdminSwitch
        label="Use data sources not cleared for a paid product, for every account"
        on={admin.restricted_sources}
        disabled={save.isPending}
        onChange={(on) => save.mutate({ restricted_sources: on })}
      />
      {admin.restricted_sources && (
        <Notice>
          They are on for every account, yours included. Turn that off to use them for your own
          requests alone.
        </Notice>
      )}
      <ReadMore
        className="disclaimer"
        more={
          <>
            Before charging for PyQxel, turn them off for every account unless you have their
            permission; your own requests are personal use. Off stops:
            <ul style={{ margin: '6px 0 0', paddingLeft: 20 }}>
              {admin.restricted_source_uses.map((use) => (
                <li key={use}>{use}</li>
              ))}
            </ul>
            Pages then use a stand-in where there is one, and say so.
          </>
        }
      >
        Free sources whose terms do not clearly allow a paid product.
      </ReadMore>
      <AdminSwitch
        label="Estimate size, value, and momentum factors from ETFs, for every account"
        on={admin.style_factors}
        disabled={save.isPending}
        onChange={(on) => save.mutate({ style_factors: on })}
      />
      <ReadMore
        className="disclaimer"
        more="The market factor comes from SPY over Treasury bills either way. On, size, value, and momentum come from ETFs (IWM, IVV, IWD, IWF, MTUM), a rough match; off, every fit uses the market factor alone."
      >
        Matters only while Ken French’s data is not used.
      </ReadMore>
      <AdminSwitch
        label="Read publishers’ news pages on PyQxel’s server, for every account"
        on={admin.article_pages}
        disabled={save.isPending}
        onChange={(on) => save.mutate({ article_pages: on })}
      />
      <ReadMore
        className="disclaimer"
        more="Off, Anthropic’s web fetch reads them on each user’s key, in Claude’s words. On, the server reads each page and gives Claude the article, free and fuller, though publishers’ terms often forbid it for a paid product. Your own requests read pages directly while either sources switch is on."
      >
        Off, PyQxel’s server never downloads a publisher’s page.
      </ReadMore>
      {save.error !== null && <ErrorNotice error={save.error} />}
    </Card>
  )
}

function AdminSwitch({
  label,
  on,
  disabled,
  onChange,
}: {
  label: string
  on: boolean
  disabled: boolean
  onChange: (on: boolean) => void
}) {
  return (
    <label className="filter-row" style={{ alignItems: 'center', gap: 10, flexWrap: 'nowrap' }}>
      <input
        type="checkbox"
        checked={on}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>{label}</span>
      <span className={`badge ${on ? 'good' : 'warning'}`}>{on ? '✓ On' : '! Off'}</span>
    </label>
  )
}

/** The app's version, and the server's when it differs, as an installed app's may. */
function AppVersion({ server }: { server?: string | null }) {
  const differs = server && server !== APP_VERSION
  return (
    <p className="disclaimer heading-with-info" id="app-version">
      <span>
        PyQxel {APP_VERSION}
        {differs ? ` · server ${server}` : ''}
      </span>
      <InfoTip topic="appVersion" />
    </p>
  )
}

function DeleteAccount({ email }: { email: string }) {
  const { signOut } = useAuth()
  const [typed, setTyped] = useState('')
  const [asking, setAsking] = useState(false)
  const remove = useMutation({ mutationFn: deleteAccount, onSuccess: signOut })
  const confirmed = typed.trim().toLowerCase() === email.toLowerCase()
  return (
    <Card
      as="form"
      title="Delete Account"
      id="delete-account"
      className="card stack"
      style={{ gap: 14 }}
      onSubmit={(event) => {
        event.preventDefault()
        if (confirmed) setAsking(true)
      }}
    >
      <div>
        <h2>Delete Account</h2>
        <p className="subtitle" style={{ color: 'var(--text-secondary)', marginTop: 2 }}>
          Deletes your account at once and for good: your API keys, holdings, backtests,
          simulations, and AI reports. Signing in again starts a new, empty account.
        </p>
      </div>
      <div className="filter-row">
        <label className="field" style={{ width: 320 }}>
          <span>Type {email} to confirm</span>
          <input
            type="email"
            autoComplete="off"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </label>
        <button type="submit" className="button danger" disabled={!confirmed || remove.isPending}>
          Delete account
        </button>
      </div>
      {remove.error !== null && <ErrorNotice error={remove.error} />}
      {asking && (
        <ConfirmDialog
          title="Delete your account?"
          confirmLabel="Delete my account"
          busy={remove.isPending}
          onCancel={() => setAsking(false)}
          onConfirm={() => remove.mutate(undefined, { onSettled: () => setAsking(false) })}
        >
          <p>
            Are you sure? This deletes the account for <strong>{email}</strong> at once, and it
            cannot be undone. You will lose:
          </p>
          <ul>
            <li>Your saved portfolio holdings</li>
            <li>Your saved backtests, including the code of your custom strategies</li>
            <li>Your Monte Carlo simulations</li>
            <li>Your AI research reports and portfolio reviews, including ones you pasted</li>
            <li>Your PyQxel API keys: any script using them stops working</li>
            <li>The link between this account and your GitHub or Google sign-in</li>
            <li>
              Your nightly screener refresh, the keys it stored on the server and the screener it
              built
            </li>
            <li>
              The provider keys kept in this browser (Anthropic, FMP, Alpha Vantage, Finnhub), which
              are removed from it. The keys themselves stay valid with those services.
            </li>
          </ul>
          <p>Signing in again later starts a new, empty account.</p>
        </ConfirmDialog>
      )}
    </Card>
  )
}
