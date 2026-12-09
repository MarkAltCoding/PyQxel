import { useEffect, useState } from 'react'
import { NavLink, useLocation, useNavigate, useParams } from 'react-router'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import {
  getAccount,
  getFactors,
  getHistory,
  getMetrics,
  getTicker,
  getVolatility,
} from '../api/endpoints'
import type { FactorRegression, VolatilityEstimate } from '../api/types'
import { ChartCard, Legend } from '../charts/ChartCard'
import { FactorChart, FactorTable } from '../charts/FactorChart'
import { PriceChart, PriceTable } from '../charts/PriceChart'
import { useChartTheme } from '../charts/theme'
import { VolatilityChart, VolatilityTable } from '../charts/VolatilityChart'
import { AlternativeCard } from '../components/AlternativeCard'
import { AnalysisPanel } from '../components/AnalysisPanel'
import { TabPanel } from '../components/TabPanel'
import { FundCard } from '../components/FundCard'
import { MetricsCard } from '../components/MetricsCard'
import { NewsCard } from '../components/NewsCard'
import { PeersCard } from '../components/PeersCard'
import { SignalsCard } from '../components/SignalsCard'
import { LoadGate } from '../components/LoadGate'
import { ErrorNotice, Notice } from '../components/Notice'
import { Segmented } from '../components/Segmented'
import { Stat } from '../components/Stat'
import { InfoTip } from '../components/InfoTip'
import {
  compact,
  exchangeName,
  money,
  number,
  percent,
  shortDate,
  signedPercent,
  tone,
} from '../lib/format'

const PERIODS = [
  { value: '1y', label: '1Y' },
  { value: '2y', label: '2Y' },
  { value: '5y', label: '5Y' },
  { value: '10y', label: '10Y' },
] as const
type Period = (typeof PERIODS)[number]['value']

const FACTOR_MODELS = [
  { value: 'ff3', label: '3 factors' },
  { value: 'carhart4', label: '4 factors' },
  { value: 'ff5', label: '5 factors' },
] as const
type FactorModel = (typeof FACTOR_MODELS)[number]['value']

/** Daily bars up to two years; weekly beyond, so long charts stay light. */
const intervalFor = (period: Period) => (period === '1y' || period === '2y' ? '1d' : '1wk')

interface VolatilityResult {
  estimate: VolatilityEstimate
  /** Why EWMA was used in place of GARCH, if it was: too short a history, as a free
   * plan's single year of a listing abroad. */
  fellBack: 'short' | null
}

async function loadVolatility(symbol: string, period: Period): Promise<VolatilityResult> {
  try {
    return { estimate: await getVolatility(symbol, period, 'garch'), fellBack: null }
  } catch (error) {
    if (error instanceof ApiError && error.status === 422) {
      return { estimate: await getVolatility(symbol, period, 'ewma'), fellBack: 'short' }
    }
    throw error
  }
}

/** A stock's tabs: its price and figures, its risk models, what is said and done about
 * the company, and Claude's report. */
type StockTab = 'overview' | 'risk' | 'news' | 'report'

function tabOf(pathname: string): StockTab {
  const last = pathname.replace(/\/+$/, '').split('/').at(-1)
  return last === 'risk' || last === 'news' || last === 'report' ? last : 'overview'
}

/** Which tab holds each card, so a link to a card (…#news) finds it wherever it is. */
const CARD_TABS: Record<string, StockTab> = {
  price: 'overview',
  fund: 'overview',
  metrics: 'overview',
  peers: 'overview',
  factors: 'risk',
  volatility: 'risk',
  news: 'news',
  signals: 'news',
  'alternative-data': 'news',
  'ai-report': 'report',
}

export function StockPage() {
  const symbol = (useParams().symbol ?? '').toUpperCase()
  const symbols = [symbol]
  return (
    <LoadGate
      page="stock"
      signature={symbol}
      title={symbol}
      what={`${symbol}’s prices, profile, metrics, peers, and news`}
      fetches={[
        { kind: 'info', symbols },
        // Asked only of a symbol known to be a fund.
        { kind: 'fund', symbols },
        // The chart's window and volatility's five years share one stored history.
        { kind: 'history', symbols, period: '5y' },
        { kind: 'metrics', symbols },
        { kind: 'signals', symbols },
        { kind: 'news', symbols },
        { kind: 'alternative', symbols },
        { kind: 'peers', symbols },
      ]}
    >
      <StockDetails key={symbol} symbol={symbol} />
    </LoadGate>
  )
}

function StockDetails({ symbol }: { symbol: string }) {
  const [period, setPeriod] = useState<Period>('1y')
  const [factorModel, setFactorModel] = useState<FactorModel>('carhart4')
  const theme = useChartTheme()

  const ticker = useQuery({ queryKey: ['ticker', symbol], queryFn: () => getTicker(symbol) })
  const interval = intervalFor(period)
  const history = useQuery({
    queryKey: ['history', symbol, period, interval],
    queryFn: () => getHistory(symbol, period, interval),
    placeholderData: keepPreviousData,
  })
  // Without size, value, and momentum, the server fits the market factor alone, whatever
  // model is asked for, so the choice of model is left out.
  const account = useQuery({ queryKey: ['account'], queryFn: () => getAccount() })
  const marketOnly = account.data?.style_factors === false
  const factors = useQuery({
    queryKey: ['factors', symbol, period, factorModel],
    queryFn: () => getFactors(symbol, period, factorModel),
    placeholderData: keepPreviousData,
  })
  // GARCH needs about four years of daily returns to estimate reliably (two years often
  // leave it with no volatility clustering and a flat line), so shorter periods are fitted
  // on five years and only the selected period is drawn.
  const volatilityPeriod: Period = period === '1y' || period === '2y' ? '5y' : period
  const volatility = useQuery({
    queryKey: ['volatility', symbol, volatilityPeriod],
    queryFn: () => loadVolatility(symbol, volatilityPeriod),
    placeholderData: keepPreviousData,
  })

  const info = ticker.data
  /** Whether the kind of security is known (or could not be looked up), so the cards that
   * do not apply to funds are left out before they spend any requests on them. */
  const kindKnown = !ticker.isLoading
  const currency = info?.currency ?? 'USD'
  // A fund holds companies rather than being one: its size and costs stand in for a
  // company's market cap and earnings.
  const fundType = info?.quote_type
  const isFund = fundType === 'ETF' || fundType === 'MUTUALFUND'
  const mutualFund = fundType === 'MUTUALFUND'

  // The page's tabs are child routes, so the gate's answer and the loaded data stay as
  // one moves between them; a card's data is fetched when its tab is first opened, and
  // the tab is kept after, so a report being written goes on in another tab.
  const base = `/stocks/${encodeURIComponent(symbol)}`
  const { pathname, hash } = useLocation()
  const navigate = useNavigate()
  const tab = tabOf(pathname)
  // A link to a card on another tab (…#ai-report) moves to the tab that holds it.
  useEffect(() => {
    const wanted = CARD_TABS[hash.slice(1)]
    if (wanted !== undefined && wanted !== tab)
      void navigate(`${base}${wanted === 'overview' ? '' : `/${wanted}`}${hash}`, { replace: true })
  }, [tab, hash, base, navigate])
  // The market beta fitted here, or, when the fit fails, the one the data provider
  // reports (Key Metrics' own, from the same cached request).
  const fittedBeta = factors.data?.fit.exposures.find((row) => row.factor === 'Mkt-RF')?.estimate
  const reportedBeta = useQuery({
    queryKey: ['metrics', symbol],
    queryFn: () => getMetrics(symbol),
    enabled: factors.isError && kindKnown && !mutualFund,
    retry: (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
  })
  const bars = history.data?.bars ?? []
  const first = bars[0]?.close
  const last = bars.at(-1)?.close
  const periodReturn = first && last ? last / first - 1 : null

  if (ticker.error instanceof ApiError && ticker.error.status === 404) {
    return (
      <div className="stack">
        <h1>{symbol}</h1>
        <ErrorNotice error={ticker.error} />
      </div>
    )
  }

  return (
    <div className="stack">
      <header className="page-header">
        <div>
          <h1>
            {symbol}
            {info?.name && (
              <span style={{ fontWeight: 400, color: 'var(--text-secondary)' }}>
                {' '}
                · {info.name}
              </span>
            )}
          </h1>
          <div className="subtitle">
            {[
              exchangeName(info?.exchange),
              fundType === 'ETF' ? 'ETF' : fundType === 'MUTUALFUND' ? 'Mutual fund' : null,
              info?.sector,
              info?.industry,
            ]
              .filter(Boolean)
              .join(' · ') || (ticker.isLoading ? 'Loading…' : '')}
          </div>
        </div>
        {/* The period sets the charts and figures of these two tabs alone. */}
        {(tab === 'overview' || tab === 'risk') && (
          <Segmented label="Period" value={period} options={PERIODS} onChange={setPeriod} />
        )}
        <nav className="subtabs" aria-label={`${symbol} pages`}>
          <NavLink to={base} end>
            Overview
          </NavLink>
          <NavLink to={`${base}/risk`}>Risk</NavLink>
          {!mutualFund && <NavLink to={`${base}/news`}>News and Signals</NavLink>}
          <NavLink to={`${base}/report`}>AI Report</NavLink>
        </nav>
      </header>

      {ticker.error !== null && <ErrorNotice error={ticker.error} />}
      {info?.quote_type === 'MONEYMARKET' && (
        <Notice>
          <span className="heading-with-info">
            <span>
              {symbol} is a money-market fund: it holds a steady $1 a share and pays its return as
              interest, so price charts, volatility, and factor models have little to show. In a
              portfolio it counts as cash.
            </span>
            <InfoTip topic="moneyMarketCash" />
          </span>
        </Notice>
      )}

      <TabPanel active={tab === 'overview'}>
        <div className="stats">
          <Stat info="price" label="Price" value={money(info?.price, currency)} />
          {isFund ? (
            <Stat
              info="notForFunds"
              label="Market cap"
              value="Not for funds"
              detail="See net assets below"
            />
          ) : (
            <Stat info="marketCap" label="Market cap" value={compact(info?.market_cap)} />
          )}
          <Stat
            info="periodReturn"
            label={`Return, ${period.toUpperCase()}`}
            value={signedPercent(periodReturn)}
            className={tone(periodReturn)}
            detail={bars.length ? `Since ${shortDate(bars[0]?.timestamp.slice(0, 10))}` : undefined}
          />
          <Stat
            info="volatilityNow"
            label="Volatility now"
            value={
              volatility.isLoading ? '…' : percent(volatility.data?.estimate.fit.current_volatility)
            }
            detail={
              volatility.isLoading
                ? 'Measuring…'
                : volatility.error
                  ? 'Could not be measured'
                  : 'Annualized, conditional'
            }
          />
          <Stat
            info="marketBeta"
            label="Market beta"
            value={
              factors.isLoading
                ? '…'
                : number(fittedBeta ?? (factors.error ? reportedBeta.data?.metrics.beta : null))
            }
            detail={
              factors.isLoading
                ? 'Measuring…'
                : factors.data
                  ? `R² ${percent(factors.data.fit.r_squared, 0)}`
                  : reportedBeta.data?.metrics.beta != null
                    ? 'As the data provider reports it'
                    : 'Could not be measured'
            }
          />
        </div>
      </TabPanel>

      <TabPanel active={tab === 'overview'}>
        <ChartCard
          id="price"
          info="priceChart"
          title="Price"
          subtitle={`Adjusted closes, ${interval === '1d' ? 'daily' : 'weekly'} · Ctrl + scroll or pinch to zoom`}
          loading={history.isLoading}
          refreshing={history.isPlaceholderData}
          error={history.error ?? undefined}
          chart={bars.length > 0 && <PriceChart bars={bars} currency={currency} />}
          table={<PriceTable bars={bars} currency={currency} />}
          empty="No price history."
          footer={history.data?.notice && <Notice tone="warning">{history.data.notice}</Notice>}
        />
      </TabPanel>

      <TabPanel active={tab === 'risk'}>
        <div className="grid-2">
          <FactorCard
            regression={factors.data}
            loading={factors.isLoading}
            refreshing={factors.isPlaceholderData}
            error={factors.error}
            model={factorModel}
            onModel={setFactorModel}
            marketOnly={marketOnly}
          />
          <ChartCard
            id="volatility"
            info="volatilityChart"
            title="Volatility"
            subtitle={
              volatility.data ? (
                <>
                  <span className="heading-with-info">
                    {volatility.data.estimate.fit.model === 'garch' ? 'GARCH(1,1)' : 'EWMA'}
                    <InfoTip
                      topic={
                        volatility.data.estimate.fit.model === 'garch' ? 'garchModel' : 'ewmaModel'
                      }
                    />
                  </span>{' '}
                  fitted on {volatilityPeriod.toUpperCase()}, annualized, with a{' '}
                  {volatility.data.estimate.fit.forecast.length}-day forecast
                </>
              ) : (
                'Annualized conditional volatility'
              )
            }
            loading={volatility.isLoading}
            refreshing={volatility.isPlaceholderData}
            error={volatility.error ?? undefined}
            legend={
              <Legend
                items={[
                  { label: 'Fitted', color: theme.series1 },
                  { label: 'Forecast', color: theme.series1, shape: 'dashed' },
                ]}
              />
            }
            chart={
              volatility.data && (
                <VolatilityChart
                  fit={volatility.data.estimate.fit}
                  since={bars[0]?.timestamp.slice(0, 10)}
                />
              )
            }
            table={volatility.data && <VolatilityTable fit={volatility.data.estimate.fit} />}
            footer={
              volatility.data && (
                <VolatilityFooter
                  estimate={volatility.data.estimate}
                  fellBack={volatility.data.fellBack}
                />
              )
            }
          />
        </div>
      </TabPanel>

      <TabPanel active={tab === 'overview'}>
        <>
          {isFund && <FundCard symbol={symbol} />}
          {/* Finnhub's free plan has no news or metrics for mutual funds, which trade only
          with the fund itself. */}
          {kindKnown && !mutualFund && (
            <MetricsCard symbol={symbol} currency={currency} fund={isFund} />
          )}
          {/* A fund holds companies rather than competing with them, so it has no peers. */}
          {kindKnown && !isFund && <PeersCard symbol={symbol} />}
        </>
      </TabPanel>

      <TabPanel active={tab === 'news'}>
        <>
          {kindKnown && !mutualFund && <NewsCard key={`news-${symbol}`} symbol={symbol} />}
          {!kindKnown ? null : isFund ? (
            <section id="signals" className="card">
              <p className="disclaimer heading-with-info" style={{ margin: 0 }}>
                <span>
                  Analyst ratings, earnings, insider trades, lobbying, government contracts, and
                  patents describe a single company, so they do not apply to {symbol}, a fund. Its
                  holdings each have their own: open one from the Overview.
                </span>
                <InfoTip topic="notForFunds" />
              </p>
            </section>
          ) : (
            <>
              <SignalsCard symbol={symbol} currency={currency} />
              <AlternativeCard symbol={symbol} />
            </>
          )}
        </>
      </TabPanel>

      <TabPanel active={tab === 'report'}>
        <AnalysisPanel key={symbol} symbol={symbol} />
      </TabPanel>
    </div>
  )
}

function FactorCard(props: {
  regression: FactorRegression | undefined
  loading: boolean
  refreshing: boolean
  error: unknown
  model: FactorModel
  onModel: (model: FactorModel) => void
  /** Only the market factor is offered, so there is no model to choose. */
  marketOnly: boolean
}) {
  const fit = props.regression?.fit
  return (
    <ChartCard
      id="factors"
      info="factorModel"
      title={props.marketOnly ? 'Market Exposure' : 'Factor Exposures'}
      subtitle={
        props.marketOnly
          ? 'Beta on the market, estimated from SPY over Treasury bills, with its 95% interval'
          : 'Betas on Fama–French factors, with 95% intervals'
      }
      actions={
        props.marketOnly ? undefined : (
          <Segmented
            label="Factor model"
            value={props.model}
            options={FACTOR_MODELS}
            onChange={props.onModel}
          />
        )
      }
      loading={props.loading}
      refreshing={props.refreshing}
      error={props.error ?? undefined}
      chart={fit && <FactorChart exposures={fit.exposures} />}
      table={fit && <FactorTable exposures={fit.exposures} />}
      footer={
        fit && (
          <>
            <div className="stats" style={{ marginTop: 14 }}>
              <Stat
                info="alpha"
                label="Alpha"
                value={signedPercent(fit.alpha.estimate, 1)}
                detail={
                  <span title={`t = ${number(fit.alpha.t_stat)}`}>
                    {Math.abs(fit.alpha.t_stat ?? 0) >= 2
                      ? 'A year, clearly different from zero'
                      : 'A year, not clearly different from zero'}
                  </span>
                }
              />
              <Stat
                info="rSquared"
                label="R²"
                value={percent(fit.r_squared, 0)}
                detail="Explained by factors"
              />
              <Stat
                info="systematicRisk"
                label="Systematic risk"
                value={percent(fit.systematic_share, 0)}
                detail={`Idiosyncratic ${percent(fit.idiosyncratic_share, 0)}`}
              />
            </div>
            {props.regression?.notice && <Notice tone="warning">{props.regression.notice}</Notice>}
          </>
        )
      }
    />
  )
}

function VolatilityFooter({
  estimate,
  fellBack,
}: {
  estimate: VolatilityEstimate
  fellBack: VolatilityResult['fellBack']
}) {
  const fit = estimate.fit
  return (
    <div className="stack" style={{ gap: 12, marginTop: 14 }}>
      <div className="stats">
        <Stat info="volatilityNow" label="Now" value={percent(fit.current_volatility)} />
        <Stat
          info="garchForecast"
          label="In 21 days"
          value={percent(fit.forecast.at(-1)?.volatility)}
          detail="Forecast"
        />
        <Stat
          info="realizedVolatility"
          label="Realized"
          value={percent(fit.realized_volatility)}
          detail={`Over ${estimate.period.toUpperCase()}`}
        />
        {fit.model === 'garch' && (
          <Stat
            info="longRunVolatility"
            label="Long run"
            value={percent(fit.long_run_volatility)}
            detail={
              fit.half_life ? `Half-life ${number(fit.half_life, 0)} days` : 'No mean reversion'
            }
          />
        )}
      </div>
      {fellBack === 'short' && (
        <Notice>
          GARCH needs about two years of daily prices, more than your keys could fetch, so EWMA,
          which needs far fewer, is shown.
        </Notice>
      )}
      {estimate.notice && <Notice tone="warning">{estimate.notice}</Notice>}
      {(fit.warnings ?? []).map((warning) => (
        <Notice key={warning} tone="warning">
          {warning}
        </Notice>
      ))}
    </div>
  )
}
