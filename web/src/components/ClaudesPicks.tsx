import { useEffect, useId, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { NO_PROGRESS, readAiStream, type AiProgress } from '../api/aiStream'
import { ApiError } from '../api/client'
import {
  deletePicks,
  estimateFirstPass,
  exportFirstPassPrompts,
  exportPicksPrompt,
  getLatestPicks,
  getPicksWaitPlans,
  getPicks,
  getPortfolios,
  getUniverseStatus,
  importFirstPass,
  importPicks,
  streamPicks,
} from '../api/endpoints'
import type {
  AccountType,
  FirstPassResult,
  ClaudePick,
  PicksBenchmark,
  PicksScope,
  PicksContext,
  PicksRequest,
  PicksResponse,
  ScreenedStock,
} from '../api/types'
import type { OutsideEffort } from '../lib/outsideClaude'
import { contextForRequest, useAdditionalContext } from '../lib/additionalContext'
import {
  handoffBlock,
  handoffWithOrders,
  hasHandoff,
  withHandoff,
  withoutHandoff,
} from '../lib/handoff'
import { ExternalClaude } from './ExternalClaude'
import { FirstPassOutside } from './FirstPassOutside'
import { WholeScreenerOption } from './WholeScreenerOption'
import { InfoTip } from './InfoTip'
import { MultiToggle } from './MultiToggle'
import { PicksCandidates } from './PicksCandidates'
import { PicksSchedule } from './PicksSchedule'
import { NoAnthropicKey } from './NoAnthropicKey'
import { PicksPerformanceCard, SavedPicksCard } from './PicksPerformance'
import { ErrorNotice, Notice } from './Notice'
import {
  AskedFor,
  FinePrint,
  PointColumn,
  ReportTabs,
  Summary,
  Verdict,
  type Tab,
} from './ReportParts'
import { Segmented } from './Segmented'
import { WaitingNote } from './WaitingNote'
import { AiProgressDetail, WebSources } from './WebSearch'
import {
  compact,
  dateTime,
  listed,
  money,
  number,
  percent,
  shortDate,
  signedPercent,
} from '../lib/format'
import { keepExport, keptExport } from '../lib/exportedPrompts'
import type { InfoKey } from '../lib/glossary'
import {
  horizonLabel,
  horizonOf,
  horizonWeeks,
  oldPricesAdvice,
  horizonProblem,
  LATEST_PICKS_KEY,
  PICKS_LIST_KEY,
  profileOf,
  storedPicksBenchmark,
  storedPicksForm,
  storePicksBenchmark,
  storedPicksScope,
  storePicksScope,
  storedScopeOthers,
  storedNextOpen,
  storeNextOpen,
  storeScopeOthers,
  scopeOf,
  withListScope,
  storePicksForm,
  type PicksForm,
  type PicksKinds,
  type PicksRisk,
  type PicksSizing,
  type PicksUnits,
  type PicksWeights,
  typedDollars,
} from '../lib/picks'
import { providerKeys } from '../lib/providerKeys'
import { badgeTone } from '../lib/tones'
import { accountTypeLabel, CAPPED_ACCOUNT_TYPES, UNTAXED_SALES } from '../lib/accounts'
import { picksAskedFor } from '../lib/askedFor'
import { keptHoldings, sellsNote } from '../lib/picks'
import {
  accountOrders,
  orderSteps,
  plannedByAccount,
  sellSteps,
  type AccountOrders,
} from '../lib/pickOrders'
import { modelName } from '../lib/modelName'
import { useWaitChoice } from '../lib/waitForData'
import { useWebSearchChoice } from '../lib/webSearch'
import { useBriefArticlesChoice } from '../lib/briefArticles'
import { BriefArticlesOption } from './BriefArticles'
import { AiOptions } from './AiOptions'
import { Card } from './Card'

const RISKS: { value: PicksRisk; label: string }[] = [
  { value: 'unset', label: 'Not set' },
  { value: 'conservative', label: 'Conservative' },
  { value: 'moderate', label: 'Moderate' },
  { value: 'aggressive', label: 'Aggressive' },
]

const UNITS: { value: PicksUnits; label: string }[] = [
  { value: 'dollars', label: 'Dollars' },
  { value: 'percent', label: 'Percentages' },
]

const SIZINGS: { value: PicksSizing; label: string }[] = [
  { value: 'amount', label: 'An amount' },
  { value: 'percent', label: 'Percentages only' },
]

const WEIGHTS: { value: PicksWeights; label: string }[] = [
  { value: 'ideal', label: 'Ideal' },
  { value: 'clean', label: 'Clean (5% steps)' },
]

const KINDS: { value: PicksKinds; label: string }[] = [
  { value: '', label: 'Stocks and ETFs' },
  { value: 'stock', label: 'Stocks only' },
  { value: 'etf', label: 'ETFs only' },
]

/** Holding periods one click away; any other is typed. */
const PRESETS: { label: string; years: string; months: string; weeks: string }[] = [
  { label: '1 week', years: '', months: '', weeks: '1' },
  { label: '1 month', years: '', months: '1', weeks: '' },
  { label: '6 months', years: '', months: '6', weeks: '' },
  { label: '1 year', years: '1', months: '', weeks: '' },
  { label: '5 years', years: '5', months: '', weeks: '' },
]

const CONVICTION_TONE = { low: 'warning', medium: 'neutral', high: 'good' } as const

const EXPORT_NAME = 'picks'
const FIRST_PASS_NAME = 'picks-first-pass'

/** What a first pass made outside the app was made for: another profile, kinds of
 * security, holdings, added tickers, or shortlist size needs a new one. */
const firstPassFingerprint = (asked: PicksRequest) => ({
  profile: asked.profile,
  holdings: asked.holdings_portfolios,
  added: asked.added_symbols,
  shortlist: asked.shortlist_size,
  context: asked.extra_context,
})

/**
 * Claude's Picks: the securities Claude would buy now and hold for a period the person
 * chooses, picked from their screener. It has two tabs that share one state, so a list
 * being written carries on while either is open: "view" shows the latest list (or an
 * earlier one opened from the saved lists) and how the lists have done; "make" asks for
 * a new list, made only when asked for, since it is billed to the account's own Anthropic
 * key, or on a schedule. Getting picks opens the "view" tab, where the list is written.
 */
export function ClaudesPicks({ tab }: { tab: 'view' | 'make' }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const idBase = useId()
  const [form, setForm] = useState<PicksForm>(storedPicksForm)
  const [webSearch, setWebSearch] = useWebSearchChoice()
  const [briefArticles, setBriefArticles] = useBriefArticlesChoice()
  const [wait, setWait] = useWaitChoice()
  const [progress, setProgress] = useState<AiProgress | null>(null)
  const [error, setError] = useState<unknown>(null)
  // An earlier list opened from the history, shown in place of the latest.
  const [opened, setOpened] = useState<string | null>(null)
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => abort.current?.abort(), [])

  const change = (next: Partial<PicksForm>) => {
    const merged = { ...form, ...next }
    setForm(merged)
    storePicksForm(merged)
  }

  const [extra, setExtra] = useAdditionalContext('picks')
  const status = useQuery({ queryKey: ['universe-status'], queryFn: getUniverseStatus })
  const portfolios = useQuery({ queryKey: ['portfolios'], queryFn: getPortfolios })
  const withHoldings = (portfolios.data?.portfolios ?? []).filter((p) => p.holdings > 0)
  const latest = useQuery({ queryKey: LATEST_PICKS_KEY, queryFn: getLatestPicks })
  const [benchmark, setBenchmark] = useState<PicksBenchmark>(storedPicksBenchmark)
  const chooseBenchmark = (next: PicksBenchmark) => {
    setBenchmark(next)
    storePicksBenchmark(next)
  }
  // One switch sets what every rebuild's performance counts; a list can be set apart.
  const [scope, setScope] = useState<PicksScope>(storedPicksScope)
  const [scopeOthers, setScopeOthers] = useState<string[]>(storedScopeOthers)
  // The lists measured on to the open after their period, each chosen on its own card.
  const [nextOpen, setNextOpen] = useState<string[]>(storedNextOpen)
  // How the shown list's limit buys went, for its handoff to the next list.
  const [orderReview, setOrderReview] = useState<string | null>(null)
  const chooseScope = (next: PicksScope) => {
    setScope(next)
    storePicksScope(next)
    setScopeOthers([])
    storeScopeOthers([])
  }
  const chooseListScope = (id: string, next: PicksScope) => {
    const others = withListScope(scopeOthers, id, next, scope)
    setScopeOthers(others)
    storeScopeOthers(others)
  }
  const earlier = useQuery({
    queryKey: ['picks', opened],
    queryFn: () => getPicks(opened!),
    enabled: opened !== null,
    staleTime: Infinity,
  })
  const shown = opened !== null ? (earlier.data ?? null) : (latest.data ?? null)

  const problem = horizonProblem(form)
  const shownHoldings = form.holdings.filter((n) => withHoldings.some((p) => p.portfolio === n))
  // Rebuilding needs a portfolio to rebuild; the amount is then the portfolio's value.
  const rebuilding = form.rebuild && shownHoldings.length > 0
  const cash = Number(form.cash)
  // Each shown portfolio's sales count as untaxed when its saved account type says so,
  // or when it is ticked here for this list alone.
  const [untaxedNow, setUntaxedNow] = useState<Record<number, boolean>>({})
  const savedUntaxed = (n: number) => {
    const type = withHoldings.find((p) => p.portfolio === n)?.account_type
    return type != null && UNTAXED_SALES.has(type)
  }
  const untaxedPortfolios = shownHoldings.filter((n) => savedUntaxed(n) || untaxedNow[n] === true)
  // Two or more portfolios are planned for each account apart: rebuilt with each one's
  // cash, or given each one's new money unless one combined amount is chosen.
  const several = shownHoldings.length >= 2
  const cashByAccount = rebuilding && several
  const moneyByAccount = !rebuilding && several && form.sizing === 'amount' && form.splitAmount
  const typedFor = (typed: Record<string, string>) =>
    Object.fromEntries(shownHoldings.map((n) => [String(n), typedDollars(typed[String(n)])]))
  const newMoney = shownHoldings.reduce((sum, n) => sum + typedDollars(form.amountBy[n]), 0)
  const request = (refresh: boolean): PicksRequest => ({
    profile: moneyByAccount ? { ...profileOf(form), amount: newMoney || null } : profileOf(form),
    ...(cashByAccount ? { cash_by_portfolio: typedFor(form.cashBy) } : {}),
    ...(moneyByAccount ? { amount_by_portfolio: typedFor(form.amountBy) } : {}),
    web_search: webSearch,
    ...(briefArticles ? { brief_articles: true } : {}),
    wait_seconds: wait,
    holdings_portfolios: shownHoldings,
    rebuild: rebuilding,
    cash_available: rebuilding && !cashByAccount && Number.isFinite(cash) && cash > 0 ? cash : 0,
    // With portfolios shown, each says for itself; the one box is for new money alone.
    untaxed_account: shownHoldings.length === 0 && form.untaxed,
    untaxed_portfolios: untaxedPortfolios,
    added_symbols: form.added,
    added_first: form.addedFirst,
    extra_context: contextForRequest(extra),
    whole_screener: form.wholeScreener,
    shortlist_size: form.shortlist,
    refresh,
  })
  // What each wait would gather for these picks; worked out on the server, fetching nothing.
  // It turns on the holding period, the kinds of security, the holdings, and the tickers
  // added alone, so only they are sent: typing notes or an amount asks nothing again.
  const full = request(false)
  const planned: PicksRequest = {
    profile: { horizon: full.profile?.horizon, asset_types: full.profile?.asset_types },
    holdings_portfolios: full.holdings_portfolios,
    added_symbols: full.added_symbols,
    added_first: full.added_first,
    whole_screener: full.whole_screener,
    shortlist_size: full.shortlist_size,
  }
  const waitPlans = useQuery({
    queryKey: ['picks-wait-plans', planned],
    queryFn: () => getPicksWaitPlans(planned),
    staleTime: 60_000,
    enabled: problem === null,
  })
  // The first pass's time, shared with the whole-screener option's own estimate.
  const firstPassEstimate = useQuery({
    queryKey: ['first-pass-estimate', planned],
    queryFn: () => estimateFirstPass(planned),
    enabled: form.wholeScreener && problem === null,
    staleTime: 5 * 60_000,
  })
  const keepLatest = (result: PicksResponse) => {
    queryClient.setQueryData(LATEST_PICKS_KEY, result)
    void queryClient.invalidateQueries({ queryKey: PICKS_LIST_KEY })
    setOpened(null)
  }

  const write = async () => {
    const controller = new AbortController()
    abort.current = controller
    setError(null)
    setProgress(NO_PROGRESS)
    // The list is written where it will be shown.
    navigate('/picks')
    document.scrollingElement?.scrollTo?.({ top: 0 })
    try {
      // Asking again for the holding period and risk already shown means new picks, not
      // the stored ones.
      const same =
        latest.data != null &&
        latest.data.context.horizon === horizonLabel(horizonOf(form)) &&
        (latest.data.context.profile.risk_tolerance ?? 'unset') === form.risk
      const response = await streamPicks(request(same), controller.signal)
      keepLatest(await readAiStream<PicksResponse>(response, setProgress))
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure)
    } finally {
      setProgress(null)
      abort.current = null
    }
  }

  // Outside the app, the whole screener's first pass comes first; its shortlist is kept
  // in this browser for the main prompt, with what it was made for.
  const [firstPass, setFirstPass] = useState<FirstPassResult | null>(() => {
    const kept = keptExport<{ key: string; result: FirstPassResult }>(FIRST_PASS_NAME)
    return kept?.result ?? null
  })
  const firstPassKey = JSON.stringify(firstPassFingerprint(request(false)))
  const keptFirstPass =
    firstPass && keptExport<{ key: string }>(FIRST_PASS_NAME)?.key === firstPassKey
      ? firstPass
      : null
  const keepFirstPass = (result: FirstPassResult | null) => {
    keepExport(FIRST_PASS_NAME, result ? { key: firstPassKey, result } : null)
    setFirstPass(result)
  }

  // Outside the app: the prompt's data is kept so the pasted answer is saved with it.
  const getPrompt = async () => {
    const asked: PicksRequest = { ...request(false), first_pass: keptFirstPass }
    try {
      const exported = await exportPicksPrompt(asked)
      keepExport(EXPORT_NAME, { request: asked, context: exported.context })
      return exported
    } catch (failure) {
      // The whole screener needs its first pass first, unless the leaders cover it all.
      if (failure instanceof ApiError && failure.status === 409)
        throw new Error('Make the first pass in step 1 first.')
      throw failure
    }
  }
  const pasteAnswer = async (response: string, effort: OutsideEffort | null) => {
    const kept = keptExport<{ request: PicksRequest; context: PicksContext }>(EXPORT_NAME)
    if (!kept) throw new Error('Get the prompt first: the answer is saved with its data.')
    keepLatest(await importPicks({ ...kept, effort_used: effort, response }))
    navigate('/picks')
  }

  const remove = async (id: string) => {
    setError(null)
    try {
      await deletePicks(id)
      setOpened(null)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: LATEST_PICKS_KEY }),
        queryClient.invalidateQueries({ queryKey: PICKS_LIST_KEY }),
      ])
    } catch (failure) {
      setError(failure)
    }
  }

  const writing = progress !== null
  const noScreener = status.data?.stocks === 0
  const oldPrices = oldPricesAdvice(
    status.data?.prices_as_of,
    status.data?.sessions_behind,
    horizonWeeks(horizonOf(form)),
  )
  const cannotWrite = problem !== null || !providerKeys().anthropic || noScreener

  // What the next picks are asked for, in one line beside the button, so the choices made
  // in the cards above can be checked without scrolling back up.
  const sizingSummary = rebuilding
    ? `Rebuild ${shownHoldings.length === 1 ? '1 portfolio' : `${shownHoldings.length} portfolios`}`
    : form.sizing === 'percent'
      ? 'Percentages only'
      : moneyByAccount
        ? newMoney > 0
          ? `${money(newMoney, 'USD', 0)} across ${shownHoldings.length} accounts`
          : 'No amount yet'
        : typedDollars(form.amount) > 0
          ? money(typedDollars(form.amount), 'USD', 0)
          : 'No amount yet'
  const askSummary = [
    problem === null ? `Hold ${horizonLabel(horizonOf(form))}` : 'Choose a holding period',
    form.risk === 'unset' ? null : `${RISKS.find((r) => r.value === form.risk)?.label} risk`,
    KINDS.find((k) => k.value === form.kinds)?.label,
    sizingSummary,
    webSearch ? 'web search on' : 'web search off',
  ].filter(Boolean)

  const progressView = progress !== null && (
    <div className="stack" style={{ gap: 10 }} aria-live="polite">
      <div className="filter-row" style={{ alignItems: 'center' }}>
        <div className="spinner" />
        <span>
          {progress.characters > 0
            ? `Writing the picks (${progress.characters.toLocaleString()} characters)…`
            : webSearch
              ? 'Reading the screener, searching the web, and reasoning…'
              : 'Reading the screener and reasoning…'}
        </span>
      </div>
      <WaitingNote
        wait={wait}
        quiet={!progress.thinking && progress.characters === 0 && !progress.searches.length}
      />
      <AiProgressDetail progress={progress} />
    </div>
  )

  if (tab === 'view')
    return (
      <div className="stack">
        <Card id="picks" title={opened !== null ? 'Earlier Picks' : 'Latest Picks'}>
          <div className="card-header">
            <div>
              <h2>{writing ? 'New Picks' : opened !== null ? 'Earlier Picks' : 'Latest Picks'}</h2>
              {shown && !writing && (
                <div className="subtitle">
                  To hold for {shown.context.horizon}
                  {shown.context.profile.risk_tolerance
                    ? ` · ${shown.context.profile.risk_tolerance} risk`
                    : ''}{' '}
                  · made {dateTime(shown.generated_at)}
                </div>
              )}
            </div>
            <div className="filter-row" style={{ alignItems: 'flex-end' }}>
              {writing ? (
                <button type="button" className="button" onClick={() => abort.current?.abort()}>
                  Cancel
                </button>
              ) : (
                <>
                  {opened !== null && (
                    <button type="button" className="button" onClick={() => setOpened(null)}>
                      Show the latest
                    </button>
                  )}
                  {shown && (
                    <Link
                      className="button"
                      to={opened !== null ? `/screener?picks=${opened}` : '/screener?picks=latest'}
                    >
                      Show in the screener
                    </Link>
                  )}
                </>
              )}
            </div>
          </div>
          {error !== null && <ErrorNotice error={error} />}
          {latest.error !== null && <ErrorNotice error={latest.error} />}
          {earlier.error !== null && <ErrorNotice error={earlier.error} />}
          {writing ? (
            progressView
          ) : shown ? (
            <PicksReportView
              response={shown}
              onDelete={shown.id ? remove : undefined}
              context={extra}
              onContext={setExtra}
              orderReview={orderReview}
              units={form.units}
              onUnits={(units) => change({ units })}
            />
          ) : latest.isLoading || earlier.isLoading ? (
            <div className="empty">
              <div className="spinner" style={{ margin: '0 auto' }} />
            </div>
          ) : (
            <div className="empty stack" style={{ gap: 12, alignItems: 'center' }}>
              <span>
                No picks yet. Say how long you would hold them, and Claude picks from your screener.
              </span>
              <Link className="button primary" to="/picks/new">
                Make your first picks
              </Link>
            </div>
          )}
        </Card>

        {!writing && shown?.id && (
          <PicksPerformanceCard
            id={shown.id}
            benchmark={benchmark}
            onBenchmark={chooseBenchmark}
            scope={scopeOf(shown.id, scope, scopeOthers)}
            onScope={(next) => chooseListScope(shown.id!, next)}
            nextOpen={nextOpen.includes(shown.id)}
            onNextOpen={(on) => setNextOpen(storeNextOpen(nextOpen, shown.id!, on))}
            onOrderReview={setOrderReview}
          />
        )}

        <SavedPicksCard
          openedId={opened}
          onOpen={(id) => {
            setOpened(id === latest.data?.id ? null : id)
            document.getElementById('picks')?.scrollIntoView?.({ behavior: 'smooth' })
          }}
          onDelete={(id) => void remove(id)}
          benchmark={benchmark}
          onBenchmark={chooseBenchmark}
          scope={scope}
          onScope={chooseScope}
          others={scopeOthers}
          onListScope={chooseListScope}
        />
      </div>
    )

  return (
    <div className="stack">
      {oldPrices && (
        <Notice tone={oldPrices.refresh ? 'warning' : undefined}>
          {oldPrices.text}
          {oldPrices.refresh && (
            <>
              {' '}
              <Link to="/screener/refresh">Change the refresh schedule</Link>.
            </>
          )}
        </Notice>
      )}
      {noScreener && (
        <Notice>
          Claude picks from the screener, which has no securities for your account yet. Turn on the{' '}
          <Link to="/screener/refresh">nightly screener refresh</Link> to build your own; the picks
          are available once it has run.
        </Notice>
      )}
      {writing && (
        <Notice>
          Claude is writing your picks. <Link to="/picks">Watch them in Your Picks</Link>.
        </Notice>
      )}

      <Card id="picks-form" title="What to Pick For">
        <div className="card-header">
          <div>
            <div className="heading-with-info">
              <h2>What to Pick For</h2>
              <InfoTip topic="claudesPicks" />
            </div>
            <div className="subtitle">
              How long you would hold the picks, and how much risk you take.
            </div>
          </div>
        </div>

        <div className="filter-row" style={{ alignItems: 'flex-end' }}>
          <fieldset className="horizon-fields">
            <legend className="heading-with-info">
              Hold for
              <InfoTip topic="picksHorizon" />
            </legend>
            <div className="field-pair">
              {(
                [
                  ['years', 'years', 60],
                  ['months', 'months', 720],
                  ['weeks', 'weeks', 3180],
                ] as const
              ).map(([name, unit, max]) => (
                <label key={name} className="horizon-part" htmlFor={`${idBase}-${name}`}>
                  <input
                    id={`${idBase}-${name}`}
                    type="number"
                    inputMode="numeric"
                    min={0}
                    max={max}
                    step={1}
                    aria-label={`Hold for, ${unit}`}
                    aria-invalid={problem !== null ? true : undefined}
                    value={form[name]}
                    onChange={(event) => change({ [name]: event.target.value })}
                  />
                  <span>{unit}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="field">
            <span>Or choose</span>
            <div className="segmented" role="group" aria-label="Common holding periods">
              {PRESETS.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  aria-pressed={
                    form.years === preset.years &&
                    form.months === preset.months &&
                    form.weeks === preset.weeks
                  }
                  onClick={() =>
                    change({ years: preset.years, months: preset.months, weeks: preset.weeks })
                  }
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>
        </div>
        {problem !== null && (
          <p className="field-problem" role="alert">
            {problem}
          </p>
        )}

        <div className="filter-row" style={{ marginTop: 12, alignItems: 'flex-end' }}>
          <div className="field">
            <span className="heading-with-info">
              Risk tolerance
              <InfoTip topic="picksRisk" />
            </span>
            <Segmented
              label="Risk tolerance"
              value={form.risk}
              options={RISKS}
              onChange={(risk) => change({ risk })}
            />
          </div>
          <label className="field">
            <span>Pick from</span>
            <select
              value={form.kinds}
              onChange={(event) => change({ kinds: event.target.value as PicksKinds })}
            >
              {KINDS.map((kind) => (
                <option key={kind.value} value={kind.value}>
                  {kind.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field" style={{ flex: 1, minWidth: 220 }}>
            <span>Anything else</span>
            <input
              type="text"
              maxLength={1000}
              placeholder="e.g. dividends; no tobacco"
              value={form.notes}
              onChange={(event) => change({ notes: event.target.value })}
            />
          </label>
        </div>
        <div className="filter-row" style={{ marginTop: 12 }}>
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={!form.sellAtEnd}
                disabled={writing}
                onChange={(event) => change({ sellAtEnd: !event.target.checked })}
              />
              Let Claude keep picks past the holding period when that is best
            </label>
            <InfoTip topic="picksSellAtEnd" />
          </span>
          {!form.sellAtEnd && (
            <span className="heading-with-info">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={form.recurring}
                  disabled={writing}
                  onChange={(event) => change({ recurring: event.target.checked })}
                />
                I will make new picks each period (recurring)
              </label>
              <InfoTip topic="picksRecurring" />
            </span>
          )}
        </div>
        {!form.sellAtEnd &&
          form.recurring &&
          withHoldings.length > 0 &&
          form.holdings.length === 0 && (
            <p className="disclaimer" style={{ margin: '4px 0 0' }}>
              For the next list to follow this one’s handoff, let it see the portfolio you buy these
              picks in, under Money and Accounts.
            </p>
          )}
      </Card>

      <Card id="picks-money" title="Money and Accounts">
        <div className="card-header">
          <div>
            <h2>Money and Accounts</h2>
            <div className="subtitle">
              How much to invest, and which of your portfolios Claude may see and rebuild.
            </div>
          </div>
        </div>
        <div className="stack" style={{ gap: 12 }}>
          {withHoldings.length > 0 && (
            <div className="field">
              <span className="heading-with-info">
                Show Claude my holdings in
                <InfoTip topic="picksHoldings" />
              </span>
              <MultiToggle
                label="Show Claude my holdings in"
                values={form.holdings
                  .filter((n) => withHoldings.some((p) => p.portfolio === n))
                  .map(String)}
                options={withHoldings.map((p) => ({ value: String(p.portfolio), label: p.name }))}
                onChange={(next) => change({ holdings: next.map(Number) })}
              />
            </div>
          )}
          {shownHoldings.length === 0 ? (
            <div className="heading-with-info">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={form.untaxed}
                  disabled={writing}
                  onChange={(event) => change({ untaxed: event.target.checked })}
                />
                I’m buying in an account whose sales aren’t taxed (an IRA, 401(k), HSA, or 529)
              </label>
              <InfoTip topic="picksUntaxedAccount" />
            </div>
          ) : (
            <fieldset className="picks-untaxed">
              <legend className="heading-with-info">
                <span className="disclaimer">Sales aren’t taxed in</span>
                <InfoTip topic="picksUntaxedAccount" />
              </legend>
              <div className="filter-row">
                {shownHoldings.map((n) => {
                  const portfolio = withHoldings.find((p) => p.portfolio === n)!
                  const type = accountTypeLabel(portfolio.account_type) ?? 'Account type not set'
                  return (
                    <label key={n} className="checkbox">
                      <input
                        type="checkbox"
                        checked={untaxedPortfolios.includes(n)}
                        disabled={writing || savedUntaxed(n)}
                        onChange={(event) =>
                          setUntaxedNow({ ...untaxedNow, [n]: event.target.checked })
                        }
                      />
                      {portfolio.name} <span className="muted">({type})</span>
                    </label>
                  )
                })}
              </div>
              <p className="disclaimer" style={{ margin: '4px 0 0' }}>
                A tick here counts for these picks alone; set each account’s type for good on the{' '}
                <Link to="/portfolio">Portfolio page</Link>.
              </p>
            </fieldset>
          )}
          {shownHoldings.length > 0 && (
            <div className="filter-row" style={{ alignItems: 'flex-end' }}>
              <span className="heading-with-info">
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={form.rebuild}
                    disabled={writing}
                    onChange={(event) => change({ rebuild: event.target.checked })}
                  />
                  Rebuild {shownHoldings.length === 1 ? 'this portfolio' : 'these portfolios'} into
                  the picks, with sell orders
                </label>
                <InfoTip topic="picksRebuild" />
              </span>
              {rebuilding && !cashByAccount && (
                <label className="field" style={{ width: 170 }}>
                  <span className="heading-with-info">
                    Cash to trade
                    <InfoTip topic="picksCashToTrade" />
                  </span>
                  <span className="money-input">
                    <span aria-hidden="true">$</span>
                    <input
                      type="number"
                      min={0}
                      step="any"
                      aria-label="Cash to trade, besides money-market funds, in dollars"
                      value={form.cash}
                      disabled={writing}
                      onChange={(event) => change({ cash: event.target.value })}
                    />
                  </span>
                </label>
              )}
            </div>
          )}
          <div className="filter-row" style={{ alignItems: 'flex-end' }}>
            {!rebuilding && (
              <div className="field">
                <span className="heading-with-info">
                  Size the picks by
                  <InfoTip topic="picksSizing" />
                </span>
                <Segmented
                  label="Size the picks by"
                  value={form.sizing}
                  options={SIZINGS}
                  onChange={(sizing) => change({ sizing })}
                />
              </div>
            )}
            {!rebuilding && several && form.sizing === 'amount' && (
              <div className="field">
                <span className="heading-with-info">
                  New money goes into
                  <InfoTip topic="picksNewMoneySplit" />
                </span>
                <Segmented
                  label="New money goes into"
                  value={form.splitAmount ? 'each' : 'one'}
                  options={[
                    { value: 'each', label: 'Each account' },
                    { value: 'one', label: 'One combined amount' },
                  ]}
                  onChange={(next) => change({ splitAmount: next === 'each' })}
                />
              </div>
            )}
            {!rebuilding && form.sizing === 'amount' && !moneyByAccount && (
              <label className="field" style={{ width: 160 }}>
                <span>Amount to invest</span>
                <span className="money-input">
                  <span aria-hidden="true">$</span>
                  <input
                    type="number"
                    min={0}
                    step="any"
                    aria-label="Amount to invest, in dollars"
                    value={form.amount}
                    onChange={(event) => change({ amount: event.target.value })}
                  />
                </span>
              </label>
            )}
            <div className="field">
              <span className="heading-with-info">
                Percentages
                <InfoTip topic="picksWeights" />
              </span>
              <Segmented
                label="Percentages"
                value={form.weights}
                options={WEIGHTS}
                onChange={(weights) => change({ weights })}
              />
            </div>
          </div>
          {(cashByAccount || moneyByAccount) && (
            <fieldset className="picks-accounts">
              <legend className="heading-with-info">
                <span className="disclaimer">
                  {cashByAccount ? 'Cash to trade in each account' : 'New money for each account'}
                </span>
                <InfoTip topic={cashByAccount ? 'picksCashByAccount' : 'picksMoneyByAccount'} />
              </legend>
              <div className="filter-row" style={{ alignItems: 'flex-start' }}>
                {shownHoldings.map((n) => {
                  const portfolio = withHoldings.find((p) => p.portfolio === n)!
                  const typed = (cashByAccount ? form.cashBy : form.amountBy)[n] ?? ''
                  const room =
                    moneyByAccount &&
                    portfolio.account_type != null &&
                    CAPPED_ACCOUNT_TYPES.has(portfolio.account_type)
                      ? portfolio.contribution_room
                      : null
                  return (
                    <label key={n} className="field" style={{ width: 190 }}>
                      <span>{portfolio.name}</span>
                      <span className="money-input">
                        <span aria-hidden="true">$</span>
                        <input
                          type="number"
                          min={0}
                          step="any"
                          aria-label={
                            cashByAccount
                              ? `Cash to trade in ${portfolio.name}, besides money-market funds, in dollars`
                              : `New money for ${portfolio.name}, in dollars`
                          }
                          value={typed}
                          disabled={writing}
                          onChange={(event) =>
                            change(
                              cashByAccount
                                ? { cashBy: { ...form.cashBy, [n]: event.target.value } }
                                : { amountBy: { ...form.amountBy, [n]: event.target.value } },
                            )
                          }
                        />
                      </span>
                      {room != null && (
                        <span className="heading-with-info muted">
                          {money(room, 'USD', 0)} room left this year
                          <InfoTip topic="contributionRoom" />
                        </span>
                      )}
                      {room != null && typedDollars(typed) > room && (
                        <span className="field-problem" role="status">
                          More than this year’s room; fine for a rollover.
                        </span>
                      )}
                    </label>
                  )
                })}
              </div>
            </fieldset>
          )}
        </div>
      </Card>

      <Card id="picks-candidates" title="What Claude Chooses From">
        <div className="card-header">
          <div>
            <div className="heading-with-info">
              <h2>What Claude Chooses From</h2>
              <InfoTip topic="pickCandidates" />
            </div>
            <div className="subtitle">
              Your screener’s leaders, plus any tickers you add. Optionally, the whole screener.
            </div>
          </div>
        </div>
        <PicksCandidates
          added={form.added}
          onChange={(added) => change({ added })}
          request={() => request(false)}
          disabled={writing}
          plusShortlist={form.wholeScreener ? form.shortlist : undefined}
        />
        <WholeScreenerOption
          checked={form.wholeScreener}
          onChange={(wholeScreener) => change({ wholeScreener })}
          shortlist={form.shortlist}
          onShortlist={(shortlist) => change({ shortlist })}
          estimate={() => estimateFirstPass(planned)}
          estimateKey={planned}
          disabled={writing}
        />
        {form.added.length > 0 && (
          <div className="field" style={{ marginTop: 8 }}>
            <span className="heading-with-info">
              Gather data first for
              <InfoTip topic="picksAddedFirst" />
            </span>
            <Segmented
              label="Gather data first for"
              value={form.addedFirst ? 'added' : 'likeliest'}
              options={[
                { value: 'added', label: 'Tickers you added' },
                { value: 'likeliest', label: 'Claude’s 25 likeliest picks' },
              ]}
              onChange={(next) => change({ addedFirst: next === 'added' })}
            />
          </div>
        )}
      </Card>

      <Card id="picks-research" title="Research and Your Context">
        <div className="card-header">
          <div>
            <h2>Research and Your Context</h2>
            <div className="subtitle">
              How long to gather data, whether Claude searches the web, and anything you want it to
              read.
            </div>
          </div>
        </div>
        <AiOptions
          folded={false}
          webSearch={webSearch}
          onWebSearch={setWebSearch}
          wait={wait}
          onWait={setWait}
          plans={waitPlans.data}
          context={extra}
          onContext={setExtra}
          disabled={writing}
          firstPassSeconds={
            form.wholeScreener ? (firstPassEstimate.data?.first_pass_seconds ?? 0) : 0
          }
        >
          <BriefArticlesOption
            checked={briefArticles}
            onChange={setBriefArticles}
            disabled={writing}
          />
        </AiOptions>
      </Card>

      <div className="action-bar" role="region" aria-label="Get Claude’s Picks">
        <p className="action-bar-summary">
          <span className="visually-hidden">Asking for: </span>
          {askSummary.join(' · ')}
        </p>
        {writing ? (
          <button type="button" className="button" onClick={() => abort.current?.abort()}>
            Cancel
          </button>
        ) : (
          <button
            type="button"
            className="button primary"
            disabled={cannotWrite}
            onClick={() => void write()}
          >
            Get Claude’s Picks
          </button>
        )}
      </div>
      {!providerKeys().anthropic && !writing && <NoAnthropicKey what="its picks" />}
      {error !== null && <ErrorNotice error={error} />}
      <ExternalClaude
        getPrompt={getPrompt}
        onPaste={pasteAnswer}
        askEffort
        saveLabel="Save picks"
        disabled={writing || problem !== null}
        webSearch={webSearch}
        waitingForFirstStep={
          form.wholeScreener && keptFirstPass === null && firstPassEstimate.data?.needed !== false
        }
        firstStep={
          form.wholeScreener ? (
            <FirstPassOutside
              exportPrompts={() => exportFirstPassPrompts(request(false))}
              importAnswers={(responses, effort) =>
                importFirstPass({ request: request(false), responses, effort_used: effort })
              }
              made={keptFirstPass}
              onMade={keepFirstPass}
              disabled={writing || problem !== null}
            />
          ) : undefined
        }
      />

      <PicksSchedule request={() => request(false)} />
    </div>
  )
}

/** The figures of a pick shown beside its reasons, each explained by its glossary entry. */
const FIGURES: {
  field: keyof ScreenedStock
  label: string
  info: InfoKey
  show: (value: number) => string
  /** Whether it is a company's figure, which an ETF does not have. */
  company?: boolean
}[] = [
  { field: 'price', label: 'Price', info: 'price', show: (v) => money(v) },
  { field: 'market_cap', label: 'Market cap', info: 'marketCap', show: compact, company: true },
  { field: 'pe_ratio', label: 'P/E', info: 'pe', show: (v) => number(v, 1), company: true },
  {
    field: 'fcf_yield',
    label: 'FCF yield',
    info: 'fcfYield',
    show: (v) => percent(v),
    company: true,
  },
  {
    field: 'revenue_growth',
    label: 'Revenue growth',
    info: 'revenueGrowth',
    show: (v) => signedPercent(v),
    company: true,
  },
  { field: 'return_1m', label: '1-month return', info: 'return1m', show: (v) => signedPercent(v) },
  {
    field: 'momentum_12_1',
    label: 'Momentum (12–1)',
    info: 'momentum12_1',
    show: (v) => signedPercent(v),
  },
  { field: 'volatility', label: 'Volatility', info: 'volatility', show: (v) => percent(v) },
]

function PickCard({
  pick,
  rank,
  figures,
  amount,
  scale,
  holdingUntil,
  units,
  held,
  placed,
}: {
  pick: ClaudePick
  rank: number
  units: PicksUnits
  /** The accounts it is bought in, by name, when the orders are shown for each account
   * above the picks instead of in each card. */
  placed?: { name: string; dollars: number | null; weight: number }[]
  /** What is held of it now, in dollars, when the portfolio is rebuilt. */
  held?: number
  /** When the holding period ends, which the last step names. */
  holdingUntil?: string | null
  /** The screener's figures for it when it was picked, when the screener held it. */
  figures: ScreenedStock | undefined
  amount: number | null | undefined
  /** The largest weight among the picks, which fills the bar. */
  scale: number
}) {
  // An order moved to the latest quote, when the screener's price was older, is sized there.
  const price = pick.quoted_price ?? figures?.price
  const steps = placed ? [] : orderSteps(pick, amount, price, holdingUntil, { held, units })
  const known = FIGURES.filter(
    (figure) =>
      figures &&
      !(figure.company && figures.asset_type === 'etf') &&
      typeof figures[figure.field] === 'number',
  )
  return (
    <li className="pick-card">
      <div className="pick-head">
        <span className="pick-rank" aria-hidden="true">
          {rank}
        </span>
        <div className="pick-name">
          <Link className="pick-symbol" to={`/stocks/${encodeURIComponent(pick.symbol)}`}>
            {pick.symbol}
          </Link>
          <span className="muted">{pick.name}</span>
        </div>
        <span className="badge">{pick.kind === 'etf' ? 'ETF' : 'Stock'}</span>
        {pick.sell_at_end === false && (
          <span className="heading-with-info">
            <span className="badge good">Kept past the period</span>
            <InfoTip topic="pickKeptPast" />
          </span>
        )}
        <span className="heading-with-info">
          <span className={`badge ${badgeTone(CONVICTION_TONE[pick.conviction])}`}>
            {pick.conviction} conviction
          </span>
          <InfoTip topic="pickConviction" />
        </span>
      </div>
      <div className="pick-weight">
        <span className="heading-with-info">
          <strong>{percent(pick.weight, 0)}</strong>
          {amount && units === 'dollars' ? (
            <span>· about {money(pick.weight * amount, 'USD', 0)}</span>
          ) : null}
          <InfoTip topic="pickWeight" />
        </span>
        <span
          className="pick-weight-bar"
          role="img"
          aria-label={`${percent(pick.weight, 0)} of the money invested`}
        >
          <span style={{ width: `${(pick.weight / scale) * 100}%` }} />
        </span>
      </div>
      <p className="pick-thesis">{pick.thesis}</p>
      <dl className="pick-plan">
        <div>
          <dt>Risk</dt>
          <dd>{pick.risk}</dd>
        </div>
        <div>
          <dt>How to buy</dt>
          <dd>{pick.entry}</dd>
        </div>
        {placed && (
          <div>
            <dt className="heading-with-info">
              <span>Bought in</span>
              <InfoTip topic="pickAccounts" />
            </dt>
            <dd>
              {placed
                .map((place) =>
                  units === 'dollars' && place.dollars != null
                    ? `${place.name}: about ${money(place.dollars, 'USD', 0)}`
                    : `${place.name}: ${percent(place.weight, 1)} of all the money`,
                )
                .join(' · ')}
            </dd>
          </div>
        )}
        {pick.order && (pick.order.limit_check || pick.order.return_at_limit != null) && (
          <div>
            <dt className="heading-with-info">
              <span>The check behind the price</span>
              <InfoTip topic="pickLimitCheck" />
            </dt>
            <dd>
              {pick.order.return_at_limit != null && (
                <span className="muted">
                  Expected {signedPercent(pick.order.return_at_limit)}
                  {pick.order.upside_at_limit != null &&
                    `, good case ${signedPercent(pick.order.upside_at_limit)}`}
                  {pick.order.downside_at_limit != null &&
                    `, bad case ${signedPercent(pick.order.downside_at_limit)}`}{' '}
                  {pick.order.order_type === 'market'
                    ? 'from the latest price.'
                    : 'from the limit price.'}{' '}
                </span>
              )}
              {pick.order.limit_check}
            </dd>
          </div>
        )}
        {steps.length > 0 && (
          <div>
            <dt className="heading-with-info">
              <span>Orders to place</span>
              <InfoTip topic="pickOrders" />
            </dt>
            <dd>
              <ol className="pick-order-steps">
                {steps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ol>
              {pick.quoted_price != null && figures?.price != null && (
                <p className="pick-order-note">
                  Moved to the latest price, {money(pick.quoted_price)}, from the screener’s{' '}
                  {money(figures.price)}, which was older.
                </p>
              )}
              <p className="pick-order-note">
                Written for a Fidelity account, whose order rules most brokers share.
              </p>
            </dd>
          </div>
        )}
        <div>
          <dt>When to sell</dt>
          <dd>{pick.exit}</dd>
        </div>
      </dl>
      {known.length > 0 ? (
        <ul className="pick-figures" aria-label={`The screener’s figures for ${pick.symbol}`}>
          {known.map((figure) => (
            <li key={figure.field}>
              <span className="heading-with-info">
                {figure.label}
                <InfoTip topic={figure.info} />
              </span>
              <strong>{figure.show(figures![figure.field] as number)}</strong>
            </li>
          ))}
        </ul>
      ) : (
        <p className="disclaimer heading-with-info">
          <span>Not in your screener, so it has no figures here.</span>
          <InfoTip topic="pickOutsideScreener" />
        </p>
      )}
    </li>
  )
}

/** The note a recurring list writes for the next. Its button adds it to the next picks'
 * additional context as a labeled block, or takes that block back out; whether it is in
 * comes from the stored context itself. */
function Handoff({
  text,
  inContext,
  onToggle,
}: {
  text: string
  /** Whether this list's handoff block is in the next picks' additional context. */
  inContext: boolean
  onToggle?: () => void
}) {
  const [copied, setCopied] = useState(false)
  return (
    <section className="stack" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <h3 style={{ margin: 0 }}>For Your Next Picks</h3>
        <InfoTip topic="picksHandoff" />
      </div>
      <p className="disclaimer" style={{ margin: 0 }}>
        Use this in the next list’s additional context, and let that list see the portfolio you
        bought these picks in, so it knows what you still hold and what to check.
      </p>
      <pre className="handoff-text">{text}</pre>
      <div className="filter-row">
        <button
          type="button"
          className="button small"
          onClick={() => {
            void navigator.clipboard
              .writeText(text)
              .then(() => setCopied(true))
              .catch(() => undefined)
          }}
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
        {onToggle && (
          <button
            type="button"
            className={`button small${inContext ? '' : ' primary'}`}
            aria-pressed={inContext}
            title={inContext ? 'Click to take it back out of the additional context.' : undefined}
            onClick={onToggle}
          >
            {inContext ? 'Added to the next picks' : 'Use in my next picks'}
          </button>
        )}
      </div>
    </section>
  )
}

/** Each account's orders, when the picks were planned for each account apart: the sells
 * placed in it first, since their proceeds pay for its buys, then its buys. */
function AccountOrdersList({
  groups,
  rebuilt,
  units,
}: {
  groups: AccountOrders[]
  rebuilt: boolean
  units: PicksUnits
}) {
  return (
    <div className="stack" style={{ gap: 14 }}>
      {groups.map((group) => (
        <section
          key={group.portfolio}
          className="pick-account pick-sells"
          aria-label={`Orders in ${group.name}`}
        >
          <h3 className="heading-with-info">
            <span>Orders in {group.name}</span>
            <InfoTip topic="picksAccountOrders" />
          </h3>
          <p className="disclaimer" style={{ margin: '0 0 8px' }}>
            {[
              accountTypeLabel(group.accountType as AccountType | null),
              group.money == null
                ? null
                : rebuilt
                  ? `Rebuilds ${money(group.money, 'USD', 0)}: its holdings and ${money(group.cash ?? 0, 'USD', 0)} of cash.`
                  : `${money(group.money, 'USD', 0)} of new money.`,
            ]
              .filter(Boolean)
              .join(' · ')}
            {units === 'percent' ? ' Percentages are of this account’s money.' : ''}
          </p>
          {group.sells.length === 0 && group.buys.length === 0 && (
            <p className="muted">No orders in this account.</p>
          )}
          {group.sells.length > 0 && (
            <>
              <h4 className="heading-with-info">
                <span>Sell first</span>
                <InfoTip topic="pickSells" />
              </h4>
              <ol className="pick-order-steps">
                {group.sells.map(({ sell, steps }) => (
                  <li key={sell.symbol}>
                    <strong>
                      {sell.action === 'sell' ? 'Sell' : 'Trim'} {sell.symbol}
                    </strong>{' '}
                    <span className="muted">{sell.reason}</span>
                    <ul>
                      {steps.map((step) => (
                        <li key={step}>{step}</li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ol>
            </>
          )}
          {group.buys.length > 0 && (
            <>
              <h4 className="heading-with-info">
                <span>Then buy</span>
                <InfoTip topic="pickOrders" />
              </h4>
              <ol className="pick-order-steps">
                {group.buys.map(({ pick, steps }) => (
                  <li key={pick.symbol}>
                    <strong>
                      {steps[0]?.startsWith('Keep') ? 'Keep' : 'Buy'} {pick.symbol} in {group.name}
                    </strong>
                    <ul>
                      {steps.map((step) => (
                        <li key={step}>{step}</li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ol>
            </>
          )}
        </section>
      ))}
      <p className="pick-order-note">
        Money cannot move between accounts: each account’s buys are paid for by its own cash
        {rebuilt ? ' and sales, which settle the next business day' : ' and new money'}.
        {rebuilt ? ` ${sellsNote(groups.flatMap((group) => group.sells.map((s) => s.sell)))}` : ''}{' '}
        Written for a Fidelity account, whose order rules most brokers share.
      </p>
    </div>
  )
}

function PicksReportView({
  response,
  onDelete,
  context: extra,
  onContext,
  orderReview,
  units,
  onUnits,
}: {
  response: PicksResponse
  onDelete?: (id: string) => void
  /** The next picks' additional context, which the handoff can be added to. */
  context?: string
  onContext?: (text: string) => void
  /** How this list's limit buys went, as the performance replay says, for the handoff. */
  orderReview?: string | null
  /** Whether orders are shown in dollars or percentages. */
  units: PicksUnits
  onUnits: (units: PicksUnits) => void
}) {
  const { report, context } = response
  const figures = new Map((response.securities ?? []).map((stock) => [stock.symbol, stock]))
  const scale = Math.max(0.01, ...report.picks.map((pick) => pick.weight))
  // A rebuilt portfolio is sized from its own value; new picks from the amount given.
  const rebuilt = context.rebuild === true
  const amount = rebuilt ? context.portfolio_value : context.profile.amount
  const holdings = new Map((context.holdings ?? []).map((holding) => [holding.symbol, holding]))
  const sells = report.sells ?? []
  const kept = rebuilt ? keptHoldings(report, context.holdings ?? []) : { unpriced: [], small: [] }
  const shownUnits: PicksUnits = amount ? units : 'percent'
  // Planned for each account: the orders are listed by account, above the picks.
  const byAccount = plannedByAccount(report, context)
  const prices = new Map(report.picks.map((pick) => [pick.symbol, figures.get(pick.symbol)?.price]))
  const groups = byAccount ? accountOrders(report, context, prices, shownUnits) : []
  const accountName = new Map((context.accounts ?? []).map((a) => [a.portfolio, a.name]))
  // A recurring list hands on its note and how its limit buys went, so the next list can
  // set its limits better.
  const handoffText = handoffWithOrders(
    report.handoff,
    context.profile.recurring ? orderReview : null,
  )
  const handoff = handoffText ? handoffBlock(handoffText, response.generated_at) : null
  const tabs: Tab[] = [
    {
      id: 'picks',
      label: 'Picks',
      count: report.picks.length,
      content: (
        <div className="stack" style={{ gap: 14 }}>
          {amount ? (
            <div className="field">
              <span className="heading-with-info">
                Show orders in
                <InfoTip topic="picksOrderUnits" />
              </span>
              <Segmented label="Show orders in" value={units} options={UNITS} onChange={onUnits} />
            </div>
          ) : null}
          {report.account_notice && <Notice>{report.account_notice}</Notice>}
          {byAccount && <AccountOrdersList groups={groups} rebuilt={rebuilt} units={shownUnits} />}
          {rebuilt && !byAccount && (
            <p className="disclaimer">
              Rebuilds {money(context.portfolio_value ?? 0, 'USD', 0)}: your holdings and{' '}
              {money(context.cash ?? 0, 'USD', 0)} of cash.
            </p>
          )}
          {sells.length > 0 && !byAccount && (
            <div className="pick-sells">
              <h3 className="heading-with-info">
                <span>Sell first</span>
                <InfoTip topic="pickSells" />
              </h3>
              <ol className="pick-order-steps">
                {sells.map((sell) => (
                  <li key={sell.symbol}>
                    <strong>
                      {sell.action === 'sell' ? 'Sell' : 'Trim'} {sell.symbol}
                    </strong>{' '}
                    <span className="muted">{sell.reason}</span>
                    <ul>
                      {sellSteps(sell, holdings.get(sell.symbol), amount, shownUnits).map(
                        (step) => (
                          <li key={step}>{step}</li>
                        ),
                      )}
                    </ul>
                  </li>
                ))}
              </ol>
              <p className="pick-order-note">
                {sellsNote(sells)} Fidelity lets you buy with the proceeds at once, but they settle
                the next business day: in a cash account, do not sell what they bought before then.
              </p>
            </div>
          )}
          {(kept.unpriced.length > 0 || kept.small.length > 0) && (
            <p className="disclaimer">
              Kept as they are:{' '}
              {[
                kept.unpriced.length > 0 &&
                  `${listed(kept.unpriced)}, which could not be priced, so the plan could not size a sale`,
                kept.small.length > 0 &&
                  `${listed(kept.small)}, too small a part of the portfolio for an order`,
              ]
                .filter(Boolean)
                .join('; ')}
              . Sell or keep them as you choose.
            </p>
          )}
          <ol className="pick-list">
            {report.picks.map((pick, index) => (
              <PickCard
                key={pick.symbol}
                pick={pick}
                rank={index + 1}
                figures={figures.get(pick.symbol)}
                amount={amount}
                scale={scale}
                holdingUntil={context.holding_until}
                units={shownUnits}
                placed={
                  byAccount
                    ? (pick.allocations ?? []).map((place) => ({
                        name: accountName.get(place.portfolio) ?? `Portfolio ${place.portfolio}`,
                        dollars: place.dollars ?? null,
                        weight: place.weight,
                      }))
                    : undefined
                }
                held={
                  rebuilt
                    ? holdings.get(pick.symbol)?.money_market
                      ? 0
                      : (holdings.get(pick.symbol)?.value ?? 0)
                    : undefined
                }
              />
            ))}
          </ol>
        </div>
      ),
    },
    ...(handoffText && handoff
      ? [
          {
            id: 'handoff',
            label: 'For your next picks',
            content: (
              <Handoff
                text={handoffText}
                inContext={hasHandoff(extra ?? '', handoff)}
                onToggle={
                  onContext
                    ? () =>
                        onContext(
                          hasHandoff(extra ?? '', handoff)
                            ? withoutHandoff(extra ?? '')
                            : withHandoff(extra ?? '', handoff),
                        )
                    : undefined
                }
              />
            ),
          },
        ]
      : []),
    {
      id: 'view',
      label: 'Market and approach',
      content: (
        <div className="stack" style={{ gap: 14 }}>
          <div>
            <h3>How the market looks for {context.horizon}</h3>
            <Summary text={report.market_view} />
          </div>
          <div>
            <h3>How these were chosen</h3>
            <Summary text={report.approach} />
          </div>
        </div>
      ),
    },
    {
      id: 'passed-over',
      label: 'Passed over',
      count: report.passed_over.length,
      content: <PointColumn title="Left out, and why" items={report.passed_over} tone="neutral" />,
    },
    {
      id: 'before-buying',
      label: 'Before you buy',
      count: report.considerations.length,
      content: (
        <div className="stack" style={{ gap: 14 }}>
          <PointColumn title="Weigh before buying" items={report.considerations} tone="warning" />
          <FinePrint title="What the data cannot show" items={report.data_limitations} />
        </div>
      ),
    },
  ]
  return (
    <article className="report">
      <AskedFor
        items={picksAskedFor(context)}
        model={response.model}
        effort={response.effort}
        version={response.app_version}
      />
      <Verdict headline={report.headline}>
        <div className="picks-facts">
          <span className="badge">Hold for {context.horizon}</span>
          <span className="badge">
            {context.candidates.length} candidates from{' '}
            {context.universe.securities.toLocaleString()} in{' '}
            {context.universe.own ? 'your screener' : 'the screener'}
            <InfoTip topic="pickCandidates" />
          </span>
          {context.universe.prices_as_of && (
            <span className="badge">Prices as of {shortDate(context.universe.prices_as_of)}</span>
          )}
        </div>
      </Verdict>
      <ReportTabs label="Parts of the picks" tabs={tabs} />
      {context.notice && (
        <div style={{ marginTop: 12 }}>
          <Notice>{context.notice}</Notice>
        </div>
      )}
      <WebSources research={context.web_research} />
      <p className="disclaimer" style={{ marginTop: 16 }}>
        Written by {modelName(response.model, response.effort)} · {dateTime(response.generated_at)}
        {response.cached && ' · stored, not billed again'} · {response.disclaimer}
      </p>
      {onDelete && response.id && (
        <button
          type="button"
          className="button ghost small danger"
          onClick={() => onDelete(response.id!)}
        >
          Delete these picks
        </button>
      )}
    </article>
  )
}
