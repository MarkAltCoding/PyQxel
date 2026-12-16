import { useEffect, useMemo, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  fitCopula,
  getHoldings,
  getPortfolios,
  getSavedHoldings,
  saveHoldings,
  getSimulation,
  listSimulations,
  simulate,
} from '../api/endpoints'
import { HoldingsTable, type HoldingRow } from '../components/HoldingsTable'
import { FollowedNotice } from '../components/PicksFollow'
import { FOLLOW_KEY } from '../lib/follow'
import { AccountSettingsFields } from '../components/AccountSettings'
import { PortfolioReviewCard } from '../components/PortfolioReviewCard'
import type {
  HoldingsResponse,
  LeftOutHolding,
  SimulationRequest,
  SimulationResponse,
} from '../api/types'
import { ChartCard, Legend } from '../charts/ChartCard'
import { CopulaHeatmap, CopulaTable } from '../charts/CopulaHeatmap'
import { FanChart, FanTable } from '../charts/FanChart'
import { useChartTheme } from '../charts/theme'
import { ErrorNotice, Notice } from '../components/Notice'
import { SavedSimulations } from '../components/SavedSimulations'
import { SearchBox } from '../components/SearchBox'
import { PresetOrCustom } from '../components/PresetOrCustom'
import { Segmented } from '../components/Segmented'
import { TabPanel } from '../components/TabPanel'
import { Stat } from '../components/Stat'
import { dateTime, listed, money, percent, signedPercent, tone } from '../lib/format'
import { readStored, writeStored } from '../lib/storage'
import { InfoTip } from '../components/InfoTip'
import { LoadGatePanel } from '../components/LoadGate'
import { useLoadGate } from '../lib/loadGate'
import { agree } from '../lib/usage'
import { Card } from '../components/Card'

const MAX_HOLDINGS = 40

/** Portfolios an account may save, as the API allows. */
const PORTFOLIOS = ['1', '2', '3', '4', '5'] as const
type PortfolioNumber = (typeof PORTFOLIOS)[number]

const PORTFOLIO_KEY = 'pyqxel.portfolio'

/** The portfolio this viewer had open last, or the first. */
function storedPortfolio(): PortfolioNumber {
  const stored = readStored(PORTFOLIO_KEY)
  return PORTFOLIOS.find((value) => value === stored) ?? '1'
}

const MAX_NAME_LENGTH = 40

/** How much of the others' history a late listing may cost, in percent; KEEP_ALL keeps
 * every holding with enough history of its own. */
const KEEP_ALL = 100
const HISTORY_CUTS = [
  { value: 25, label: '25%' },
  { value: 50, label: '50%' },
  { value: 75, label: '75%' },
  { value: KEEP_ALL, label: 'Keep all' },
] as const
const HISTORY_CUT_KEY = 'pyqxel.historyCut'

/** The cutoff this viewer chose before, or half. */
function storedHistoryCut(): number {
  const stored = Number(readStored(HISTORY_CUT_KEY))
  return Number.isInteger(stored) && stored >= 1 && stored <= KEEP_ALL ? stored : 50
}

/** The cutoff as the API takes it: a fraction, or null to keep all. */
const asFraction = (percentCut: number): number | null =>
  percentCut >= KEEP_ALL ? null : percentCut / 100

type Row = HoldingRow

/** The least history a late listing must cut before its cutoff is offered: 2%, about
 * five weeks of five years. */
const LATE_START_SHOWN = 0.02

/** Unsaved edits to one portfolio. */
interface Draft {
  rows: Row[]
  name: string
}

const HORIZONS = [
  { value: 21, label: '1M' },
  { value: 63, label: '3M' },
  { value: 126, label: '6M' },
  { value: 252, label: '1Y' },
] as const

/** Longest horizon a simulation may run, in trading days, as the API allows. */
const MAX_HORIZON_DAYS = 1260

/** Paths simulated when the run is small enough, and the API's limits on a run's size:
 * paths x days, and paths x days x holdings. */
const DEFAULT_PATHS = 10_000
const MAX_PATH_DAYS = 2_600_000
const MAX_DRAWS = 15_000_000

/** The most paths, in hundreds and up to the default, a run of this size may have. */
function pathsFor(horizon: number, holdings: number): number {
  const fits = Math.min(MAX_PATH_DAYS / horizon, MAX_DRAWS / (horizon * Math.max(1, holdings)))
  return Math.max(100, Math.min(DEFAULT_PATHS, Math.floor(fits / 100) * 100))
}

const DEPENDENCE = [
  { value: 'student_t', label: 'Student t' },
  { value: 'gaussian', label: 'Gaussian' },
  { value: 'empirical', label: 'Historical' },
] as const

const COPULA_PERIODS = [
  { value: '1y', label: '1Y' },
  { value: '2y', label: '2Y' },
  { value: '5y', label: '5Y' },
] as const

/** Whether a typed share count can be saved: a number, zero or more. Zero removes the
 * holding when the portfolio is saved; blank is a count not yet entered. */
const validShares = (shares: string): boolean =>
  shares.trim() !== '' && Number.isFinite(Number(shares)) && Number(shares) >= 0

const toRows = (data: HoldingsResponse | undefined): Row[] =>
  (data?.holdings ?? []).map((holding) => ({
    symbol: holding.symbol,
    shares: String(holding.shares),
  }))

/** The page's tabs: the holdings themselves, the risk models run on them, and Claude's
 * review of them. */
type PortfolioTab = 'holdings' | 'risk' | 'review'

const TAB_PATHS: Record<PortfolioTab, string> = {
  holdings: '/portfolio',
  risk: '/portfolio/risk',
  review: '/portfolio/review',
}

function tabOf(pathname: string): PortfolioTab {
  const path = pathname.replace(/\/+$/, '')
  return path === TAB_PATHS.risk ? 'risk' : path === TAB_PATHS.review ? 'review' : 'holdings'
}

/** Which tab holds each card, so a link to a card (…#ai-review) finds it wherever it is. */
const CARD_TABS: Record<string, PortfolioTab> = {
  holdings: 'holdings',
  'late-listings': 'risk',
  simulation: 'risk',
  comovement: 'risk',
  'ai-review': 'review',
  'claudes-picks': 'review',
}

export function PortfolioPage() {
  const queryClient = useQueryClient()
  const [selected, setSelected] = useState<PortfolioNumber>(storedPortfolio)
  const [historyCut, setHistoryCut] = useState(storedHistoryCut)
  // How much the latest-listed holding would cut off the others' history, from the
  // co-movement fit; the cutoff is offered only when it matters.
  const [lateStartCut, setLateStartCut] = useState(0)
  const portfolio = Number(selected)
  const portfolios = useQuery({ queryKey: ['portfolios'], queryFn: getPortfolios })
  // The saved symbols come first, with no provider request, so the page can say what
  // pricing them would spend before it does.
  const saved = useQuery({
    queryKey: ['saved-holdings', portfolio],
    queryFn: () => getSavedHoldings(portfolio),
  })
  const savedSymbols = (saved.data?.holdings ?? []).map((holding) => holding.symbol)
  const signature = (symbols: string[]) => `${portfolio}:${[...symbols].sort().join(',')}`
  const gate = useLoadGate(
    'portfolio',
    signature(savedSymbols),
    [
      { kind: 'info', symbols: savedSymbols },
      // Gains, 52-week ranges, and co-movement share one stored history per holding.
      { kind: 'history', symbols: savedSymbols, period: '5y' },
    ],
    saved.data !== undefined,
  )
  const holdings = useQuery({
    queryKey: ['holdings', portfolio],
    queryFn: () => getHoldings(portfolio),
    placeholderData: keepPreviousData,
    enabled: gate.allowed,
  })
  const loaded = holdings.isPlaceholderData ? undefined : holdings.data
  // Unsaved edits of each portfolio, kept while switching between them.
  const [drafts, setDrafts] = useState<Partial<Record<PortfolioNumber, Draft>>>({})
  // A held ticker added again is shown rather than added twice.
  const [highlight, setHighlight] = useState<{ symbol: string } | null>(null)
  const draft = drafts[selected]
  const dirty = draft !== undefined
  const summary = portfolios.data?.portfolios.find((p) => p.portfolio === portfolio)
  const savedName = loaded?.name ?? `Portfolio ${portfolio}`
  const rows = draft?.rows ?? toRows(loaded)
  const name = draft?.name ?? savedName

  const save = useMutation({
    mutationFn: () =>
      saveHoldings(
        portfolio,
        // A holding set to zero shares is one the person no longer holds: saving drops it.
        rows
          .map((row) => ({ symbol: row.symbol, shares: Number(row.shares) }))
          .filter((holding) => holding.shares > 0),
        name.trim() && name.trim() !== savedName ? name.trim() : undefined,
      ),
    onSuccess: (data) => {
      // The user is editing a loaded page: the new holdings load without asking again.
      agree(`portfolio:${signature(data.holdings.map((holding) => holding.symbol))}`)
      queryClient.setQueryData(['saved-holdings', portfolio], data)
      queryClient.setQueryData(['holdings', portfolio], data)
      void queryClient.invalidateQueries({ queryKey: ['portfolios'] })
      // A hand save stops the portfolio following a list of picks.
      void queryClient.invalidateQueries({ queryKey: FOLLOW_KEY })
      discard()
    },
  })

  const edit = (next: Partial<Draft>) =>
    setDrafts((current) => ({ ...current, [selected]: { rows, name, ...next } }))
  const discard = () =>
    setDrafts((current) => {
      const next = { ...current }
      delete next[selected]
      return next
    })
  const invalid = rows.some((row) => !validShares(row.shares)) || !name.trim()
  const dropped = rows.filter((row) => validShares(row.shares) && Number(row.shares) === 0)

  const priced = (loaded?.holdings ?? []).filter(
    (holding) => holding.weight !== null && holding.weight !== undefined && holding.weight > 0,
  )
  const options = PORTFOLIOS.map((value) => {
    const summary = portfolios.data?.portfolios.find((p) => String(p.portfolio) === value)
    const unsaved = drafts[value] !== undefined ? ' •' : ''
    return { value, label: `${summary?.name ?? `Portfolio ${value}`}${unsaved}` }
  })

  // The page's tabs are child routes, so unsaved edits, a simulation on screen, and a
  // review being written stay as one moves between them (TabPanel keeps each tab).
  const { pathname, hash } = useLocation()
  const navigate = useNavigate()
  const tab = tabOf(pathname)
  // A link to a card on another tab (…#simulation) moves to the tab that holds it.
  useEffect(() => {
    const wanted = CARD_TABS[hash.slice(1)]
    if (wanted !== undefined && wanted !== tab)
      void navigate(`${TAB_PATHS[wanted]}${hash}`, { replace: true })
  }, [tab, hash, navigate])

  return (
    <div className="stack">
      <header className="page-header">
        <div>
          <h1>Portfolio</h1>
          <div className="subtitle">
            Your holdings, how they could fare, and how they move together. Save up to five
            portfolios.
          </div>
        </div>
        <Segmented
          label="Portfolio"
          value={selected}
          options={options}
          onChange={(next) => {
            writeStored(PORTFOLIO_KEY, next)
            save.reset()
            setSelected(next)
          }}
        />
        <nav className="subtabs" aria-label="Portfolio pages">
          <NavLink to="/portfolio" end>
            Holdings
          </NavLink>
          <NavLink to="/portfolio/risk">Risk</NavLink>
          <NavLink to="/portfolio/review">AI Review</NavLink>
        </nav>
      </header>

      {!gate.allowed ? (
        <LoadGatePanel
          gate={gate}
          what={`prices for ${saved.data?.name ?? 'this portfolio'}’s ${savedSymbols.length} holdings`}
        />
      ) : (
        <>
          <TabPanel active={tab === 'holdings'}>
            <Card title="Holdings" id="holdings" aria-busy={holdings.isPlaceholderData}>
              <div className="card-header">
                <div>
                  <h2>Holdings</h2>
                  <div className="subtitle">
                    Valued at the latest prices · {money(loaded?.total_value)} in total
                  </div>
                </div>
                <div className="filter-row">
                  <label className="inline-field">
                    <span>Name</span>
                    <input
                      type="text"
                      aria-label="Portfolio name"
                      maxLength={MAX_NAME_LENGTH}
                      style={{ width: 180 }}
                      value={name}
                      aria-invalid={!name.trim()}
                      onChange={(event) => edit({ name: event.target.value })}
                    />
                  </label>
                  {/* Kept in place while hidden, so it does not shift the row on the first edit. */}
                  <button
                    type="button"
                    className="button ghost"
                    onClick={discard}
                    disabled={!dirty}
                    aria-hidden={!dirty || undefined}
                    style={dirty ? undefined : { visibility: 'hidden' }}
                  >
                    Discard
                  </button>
                  {dirty || save.isPending ? (
                    <button
                      type="button"
                      className="button primary"
                      disabled={invalid || save.isPending}
                      onClick={() => save.mutate()}
                    >
                      {save.isPending ? 'Saving…' : 'Save'}
                    </button>
                  ) : (
                    <span className="saved-state" role="status">
                      <span aria-hidden="true">✓</span> Saved
                    </span>
                  )}
                </div>
              </div>
              {holdings.error !== null && <ErrorNotice error={holdings.error} />}
              {save.error !== null && <ErrorNotice error={save.error} />}
              {summary && <AccountSettingsFields key={summary.portfolio} summary={summary} />}
              <FollowedNotice portfolio={portfolio} dirty={dirty} />
              <HoldingsTable
                rows={rows}
                holdings={loaded?.holdings ?? []}
                totalValue={loaded?.total_value}
                dirty={dirty}
                onShares={(symbol, shares) =>
                  edit({ rows: rows.map((r) => (r.symbol === symbol ? { ...r, shares } : r)) })
                }
                onRemove={(symbol) => edit({ rows: rows.filter((r) => r.symbol !== symbol) })}
                highlight={highlight}
              />
              {rows.length === 0 && !holdings.isLoading && (
                <div className="empty">No holdings yet. Add your first one below.</div>
              )}
              <div className="filter-row" style={{ marginTop: 14 }}>
                <div style={{ flex: 1, maxWidth: 360 }}>
                  <SearchBox
                    clearOnSelect
                    label="Add a holding"
                    placeholder={
                      rows.length >= MAX_HOLDINGS
                        ? `At most ${MAX_HOLDINGS} holdings`
                        : 'Add a holding'
                    }
                    onSelect={(symbol) => {
                      if (rows.some((row) => row.symbol === symbol)) {
                        setHighlight({ symbol })
                        return
                      }
                      if (rows.length >= MAX_HOLDINGS) return
                      edit({ rows: [...rows, { symbol, shares: '' }] })
                    }}
                  />
                </div>
                <span className="muted">
                  {rows.length} of {MAX_HOLDINGS} holdings
                  {dirty ? ' · Enter share counts, then save.' : ''}
                  {dropped.length > 0 &&
                    ` Saving removes ${listed(dropped.map((row) => row.symbol))}, set to 0 shares.`}
                </span>
              </div>
              {/* Shown while editing too: it is about the saved holdings, and hiding it on the
                first edit made the page jump. */}
              {loaded?.notice && (
                <div style={{ marginTop: 12 }}>
                  <Notice tone="warning">{loaded.notice}</Notice>
                </div>
              )}
            </Card>
          </TabPanel>

          <TabPanel active={tab === 'risk'}>
            {/* Only when a holding starts late enough to matter; with every holding listed
                long ago there is nothing to choose. */}
            {lateStartCut >= LATE_START_SHOWN && (
              <Card title="Late Listings" id="late-listings">
                <div className="card-header" style={{ marginBottom: 0 }}>
                  <div>
                    <div className="heading-with-info">
                      <h2>Late Listings</h2>
                      <InfoTip topic="historyCut" />
                    </div>
                    <div className="subtitle">
                      Leave out a recent listing when it would cut more than this from the other
                      holdings’ history.
                    </div>
                  </div>
                  <PresetOrCustom
                    label="Most history a late listing may cost"
                    presets={HISTORY_CUTS}
                    value={historyCut}
                    onChange={(next) => {
                      writeStored(HISTORY_CUT_KEY, String(next))
                      setHistoryCut(next)
                    }}
                    min={1}
                    max={99}
                    unit="% of history"
                  />
                </div>
              </Card>
            )}

            <SimulationCard
              key={`simulation-${portfolio}`}
              maxHistoryCut={asFraction(historyCut)}
              holdings={priced.map((h) => ({ symbol: h.symbol, weight: h.weight! }))}
              initialValue={loaded?.total_value ?? 0}
              stale={dirty || holdings.isPlaceholderData}
            />
            <CopulaCard
              onHistoryCut={setLateStartCut}
              symbols={priced.map((h) => h.symbol)}
              maxHistoryCut={asFraction(historyCut)}
              stale={dirty || holdings.isPlaceholderData}
            />
          </TabPanel>

          <TabPanel active={tab === 'review'}>
            <PortfolioReviewCard
              key={`review-${portfolio}`}
              portfolio={portfolio}
              hasHoldings={priced.length > 0}
              portfolios={portfolios.data?.portfolios ?? []}
              stale={dirty || holdings.isPlaceholderData}
            />
            <section id="claudes-picks" className="card link-card">
              <div>
                <h2>Claude’s Picks</h2>
                <p className="subtitle">
                  What Claude would buy from your screener. The review above can weigh them.
                </p>
              </div>
              <Link className="button" to="/picks">
                Open Claude’s Picks
              </Link>
            </section>
          </TabPanel>
        </>
      )}
    </div>
  )
}

/** Says which holdings an analysis could not use, and why, so its figures are read as
 * covering only the rest. */
function LeftOutNotice({
  leftOut,
  share,
  rest,
}: {
  leftOut: LeftOutHolding[]
  /** Share of the portfolio's value they hold, when known. */
  share?: number
  /** What became of the holdings kept. */
  rest: string
}) {
  if (leftOut.length === 0) return null
  return (
    <Notice tone="warning">
      <div className="heading-with-info">
        <strong>
          Left out: {listed(leftOut.map((h) => h.symbol))}
          {share !== undefined && ` (${percent(share, 0)} of the portfolio)`}
        </strong>
        <InfoTip topic="leftOutHoldings" />
      </div>
      <ul style={{ margin: '4px 0', paddingLeft: 18 }}>
        {leftOut.map((holding) => (
          <li key={holding.symbol}>
            {holding.symbol}: {holding.detail}
          </li>
        ))}
      </ul>
      {rest}
    </Notice>
  )
}

/** A history period as words: "5y" as "5 years", "6mo" as "6 months". */
function historyWords(period: string): string {
  const match = /^(\d+)(y|mo|d)$/.exec(period)
  if (!match) return period
  const count = Number(match[1])
  const unit = { y: 'year', mo: 'month', d: 'day' }[match[2] as 'y' | 'mo' | 'd']
  return `${count} ${unit}${count === 1 ? '' : 's'}`
}

/** Normalizes rounding so weights sum to exactly one, as the API requires. */
function normalized(holdings: { symbol: string; weight: number }[]) {
  const total = holdings.reduce((sum, h) => sum + h.weight, 0)
  return holdings.map((h) => ({ symbol: h.symbol, weight: h.weight / total }))
}

function SimulationCard({
  holdings,
  initialValue,
  maxHistoryCut,
  stale,
}: {
  holdings: { symbol: string; weight: number }[]
  initialValue: number
  /** Most of the others' history a late listing may cost, as a fraction; null keeps all. */
  maxHistoryCut: number | null
  stale: boolean
}) {
  const theme = useChartTheme()
  const [horizon, setHorizon] = useState(63)
  const [dependence, setDependence] = useState<(typeof DEPENDENCE)[number]['value']>('student_t')
  const queryClient = useQueryClient()
  const run = useMutation({
    mutationFn: (request: SimulationRequest) => simulate(request),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['saved-simulations'] }),
  })
  // An earlier simulation opened from the saved ones, in place of the latest run.
  const [opened, setOpened] = useState<string | null>(null)
  const earlier = useQuery({
    queryKey: ['simulation', opened],
    queryFn: () => getSimulation(opened!),
    enabled: opened !== null,
    staleTime: Infinity,
  })
  // The saved list, shared with SavedSimulations below, names the run opened from it.
  const saved = useQuery({ queryKey: ['saved-simulations'], queryFn: listSimulations })
  const openedItem = saved.data?.items.find((item) => item.id === opened)
  const openedIsNewest = opened !== null && saved.data?.items[0]?.id === opened
  const result: SimulationResponse | undefined = opened !== null ? earlier.data : run.data
  const summary = result?.simulation
  const risk95 = summary?.risk.find((r) => Math.abs(r.confidence - 0.95) < 1e-9)
  const drawdown = summary?.max_drawdown.percentiles.find((p) => p.percentile === 50)

  const start = initialValue > 0 ? initialValue : 10_000
  const disabled = holdings.length === 0 || stale || run.isPending
  const weightOf = new Map(result?.holdings.map((h) => [h.symbol, h.weight]))
  const leftOutShare = (result?.left_out ?? []).reduce(
    (sum, h) => sum + (weightOf.get(h.symbol) ?? 0),
    0,
  )
  const cash = result?.cash ?? []

  return (
    <ChartCard
      id="simulation"
      info="monteCarlo"
      title="Simulated Outcomes"
      subtitle={
        summary
          ? `${summary.paths.toLocaleString()} paths over ${summary.horizon} trading days, fitted on ${historyWords(result.period)} of history`
          : 'Monte Carlo paths from the holdings’ historical returns and how they co-move'
      }
      actions={
        <>
          <PresetOrCustom
            label="Horizon"
            presets={HORIZONS}
            value={horizon}
            onChange={setHorizon}
            min={1}
            max={MAX_HORIZON_DAYS}
            unit="trading days"
          />
          <Segmented
            label="Dependence"
            value={dependence}
            options={DEPENDENCE}
            onChange={setDependence}
          />
          <button
            type="button"
            className="button primary"
            disabled={disabled}
            onClick={() => {
              setOpened(null)
              run.mutate({
                holdings: normalized(holdings),
                horizon,
                dependence,
                paths: pathsFor(horizon, holdings.length),
                initial_value: start,
                period: '5y',
                max_history_cut: maxHistoryCut,
              })
            }}
          >
            {run.isPending ? 'Simulating…' : summary ? 'Run again' : 'Run simulation'}
          </button>
        </>
      }
      loading={(run.isPending && !summary) || (opened !== null && earlier.isLoading)}
      refreshing={run.isPending}
      error={(opened !== null ? earlier.error : run.error) ?? undefined}
      empty={
        holdings.length === 0
          ? 'Save holdings with prices to simulate them.'
          : stale
            ? 'Save your changes to simulate the new holdings.'
            : 'Run a simulation to see the range of outcomes.'
      }
      legend={
        <Legend
          items={[
            { label: 'Median', color: theme.seq600 },
            { label: 'Middle 50%', color: theme.seq200, shape: 'box' },
            { label: '90% range', color: theme.seq100, shape: 'box' },
          ]}
        />
      }
      chart={summary && <FanChart fan={summary.fan_chart} initial={summary.initial_value} />}
      table={summary && <FanTable fan={summary.fan_chart} />}
      footer={
        <>
          {opened !== null && summary && !openedIsNewest && (
            <div className="filter-row" style={{ alignItems: 'center', marginTop: 14 }}>
              <Notice>
                {openedItem
                  ? `Showing the saved run from ${dateTime(openedItem.saved_at)}.`
                  : 'Showing a saved run.'}
              </Notice>
              <button type="button" className="button" onClick={() => setOpened(null)}>
                Show the latest run
              </button>
            </div>
          )}
          {summary && (
            <div className="stack" style={{ gap: 12, marginTop: 14 }}>
              <div className="stats">
                <Stat
                  info="expectedReturn"
                  label="Expected return"
                  value={signedPercent(summary.expected_return)}
                  className={tone(summary.expected_return)}
                />
                <Stat
                  info="medianReturn"
                  label="Median return"
                  value={signedPercent(summary.median_return)}
                  className={tone(summary.median_return)}
                />
                <Stat
                  info="chanceOfLoss"
                  label="Chance of a loss"
                  value={percent(summary.probability_of_loss, 0)}
                />
                <Stat
                  info="valueAtRisk"
                  label="Value at Risk"
                  value={money(risk95?.value_at_risk_amount, 'USD', 0)}
                  detail={`95% level · ${percent(risk95?.value_at_risk)} of value`}
                />
                <Stat
                  info="expectedShortfall"
                  label="Expected shortfall"
                  value={money(risk95?.conditional_value_at_risk_amount, 'USD', 0)}
                  detail="Average loss in the worst 5%"
                />
                <Stat
                  info="medianMaxDrawdown"
                  label="Median max drawdown"
                  value={percent(drawdown?.value)}
                  detail="Typical worst fall from a peak"
                />
              </div>
              <LeftOutNotice
                leftOut={result.left_out ?? []}
                share={leftOutShare}
                rest="The simulation covers the other holdings, scaled up in proportion to make up the whole portfolio."
              />
              {cash.length > 0 && (
                <Notice>
                  <span className="heading-with-info">
                    <span>
                      {listed(cash)}{' '}
                      {cash.length > 1 ? 'are money-market funds' : 'is a money-market fund'},
                      simulated as cash: {cash.length > 1 ? 'they keep their' : 'it keeps its'}{' '}
                      value, with no gains, losses, or interest.
                    </span>
                    <InfoTip topic="moneyMarketCash" />
                  </span>
                </Notice>
              )}
              {(summary.warnings ?? []).map((warning) => (
                <Notice key={warning} tone="warning">
                  {warning}
                </Notice>
              ))}
              {result.notice && <Notice tone="warning">{result.notice}</Notice>}
              <p className="disclaimer">{result.disclaimer}</p>
            </div>
          )}
          <SavedSimulations
            symbols={holdings.map((holding) => holding.symbol)}
            openedId={opened}
            onOpen={setOpened}
            onDeleted={(id) => {
              if (id === opened) setOpened(null)
            }}
          />
        </>
      }
    />
  )
}

function CopulaCard({
  symbols,
  maxHistoryCut,
  stale,
  onHistoryCut,
}: {
  symbols: string[]
  /** Told how much a late listing would cut off the others' history, once known. */
  onHistoryCut: (cut: number) => void
  /** Most of the others' history a late listing may cost, as a fraction; null keeps all. */
  maxHistoryCut: number | null
  stale: boolean
}) {
  const [period, setPeriod] = useState<(typeof COPULA_PERIODS)[number]['value']>('5y')
  const key = useMemo(() => [...symbols].sort().join(','), [symbols])
  const fit = useQuery({
    queryKey: ['copula', key, period, maxHistoryCut],
    queryFn: () => fitCopula(symbols, period, maxHistoryCut),
    enabled: symbols.length >= 2 && !stale,
    placeholderData: keepPreviousData,
    staleTime: 30 * 60_000,
  })
  const data = fit.data
  useEffect(() => {
    if (symbols.length < 2) onHistoryCut(0)
    else if (data) onHistoryCut(data.history_cut ?? 0)
  }, [data, symbols.length, onHistoryCut])
  return (
    <ChartCard
      id="comovement"
      info="copula"
      title="How the Holdings Move Together"
      subtitle={
        data
          ? `How closely each pair moves together, over ${data.observations.toLocaleString()} shared trading days`
          : 'How closely each pair of holdings moves together'
      }
      actions={
        <Segmented label="History" value={period} options={COPULA_PERIODS} onChange={setPeriod} />
      }
      loading={fit.isLoading}
      refreshing={fit.isPlaceholderData}
      error={fit.error ?? undefined}
      empty={
        symbols.length < 2
          ? 'Save at least two priced holdings to see how they move together.'
          : 'Save your changes to update.'
      }
      chart={data && <CopulaHeatmap fit={data} />}
      table={data && <CopulaTable fit={data} />}
      footer={
        data && (
          <div className="stack" style={{ gap: 12, marginTop: 14 }}>
            <p className="disclaimer">
              {data.preferred === 'student_t'
                ? 'Best fit: holdings tend to fall together in a crash, more than their usual co-movement suggests.'
                : 'Best fit: crashes are no more shared than the holdings’ usual co-movement suggests.'}
            </p>
            <LeftOutNotice
              leftOut={data.left_out ?? []}
              rest={`The matrix compares the other ${data.symbols.length} holdings.`}
            />
            {[...(data.warnings ?? []), ...(data.notice ? [data.notice] : [])].map((warning) => (
              <Notice key={warning} tone="warning">
                {warning}
              </Notice>
            ))}
          </div>
        )
      }
    />
  )
}
