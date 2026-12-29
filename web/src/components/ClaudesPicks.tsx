import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { NO_PROGRESS, readAiStream, type AiProgress } from '../api/aiStream'
import { ApiError } from '../api/client'
import {
  deletePicks,
  estimateFirstPass,
  exportFirstPassPrompts,
  exportPicksPrompt,
  getLatestPicks,
  getBilling,
  getPicksWaitPlans,
  startBackgroundPicks,
  getBackgroundPrompt,
  getBackgroundRequest,
  getPicks,
  getPortfolios,
  getUniverseStatus,
  importArticleWriteUps,
  importFirstPass,
  importPicks,
  streamPicks,
} from '../api/endpoints'
import type {
  BackgroundPicksStatus,
  ArticleAnswer,
  FirstPassResult,
  PicksBenchmark,
  PicksScope,
  PicksContext,
  PicksPromptExport,
  PicksRequest,
  PicksUsage,
  PicksResponse,
} from '../api/types'
import { PICKS_OPENING, staleWeekNotice, type OutsideEffort } from '../lib/outsideClaude'
import { contextForRequest, useAdditionalContext } from '../lib/additionalContext'
import { ExternalClaude, type ExportedPrompt } from './ExternalClaude'
import { FirstPassOutside } from './FirstPassOutside'
import { ArticleWriterChoice, OutsideArticles } from './OutsideArticles'
import {
  completedNote,
  storeArticleWriter,
  storedArticleWriter,
  type ArticleWriter,
} from '../lib/outsideArticles'
import { NoAnthropicKey } from './NoAnthropicKey'
import { SavedPicksCard } from './PicksPerformance'
import { ErrorNotice, Notice } from './Notice'
import { PicksSchedule } from './PicksSchedule'
import {
  PicksGoalCard,
  PicksMoneyCard,
  PicksResearchCard,
  PicksSourcesCard,
} from './PicksFormCards'
import { AutomaticChecksSwitch } from './PicksChecks'
import { FollowSwitch } from './PicksFollow'
import { RunCheckButton } from './PicksClaudeCheck'
import { PicksRun, type RunTab } from './PicksRun'
import { WaitingNote } from './WaitingNote'
import { AiProgressDetail } from './WebSearch'
import { dateTime, money } from '../lib/format'
import { usePicksChecks } from '../lib/checks'
import { keepExport, keptExport } from '../lib/exportedPrompts'
import {
  cashLeft,
  horizonLabel,
  horizonOf,
  horizonWeeks,
  oldPricesAdvice,
  horizonProblem,
  LATEST_PICKS_KEY,
  PICKS_KINDS,
  PICKS_LIST_KEY,
  PICKS_RISKS,
  picksMoney,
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
  withoutListTicks,
  type PicksForm,
  typedDollars,
} from '../lib/picks'
import { checksKey } from '../lib/checks'
import { providerKeys } from '../lib/providerKeys'
import {
  ALL_DATA,
  effectiveWait,
  fullPlan,
  IN_APP_SECONDS,
  runTime,
  shownWait,
  useWaitChoice,
} from '../lib/waitForData'
import {
  BACKGROUND_PICKS_KEY,
  backgroundGoing,
  endBackgroundNote,
  markPromptUsed,
  useBackgroundPicks,
  useBackgroundRequest,
  usePromptUsed,
} from '../lib/backgroundPicks'
import { BILLING_QUERY_KEY, creditShortfall } from '../lib/billing'
import {
  BackgroundConsent,
  BackgroundPicksNotice,
  BuiltPromptNote,
  PromptHolds,
} from './BackgroundPicks'
import { useWebSearchChoice } from '../lib/webSearch'
import { Card } from './Card'

/** The section of a list a link's hash points at: its performance, or its checks. */
/** An exported picks prompt with a warning when the period it plans has already begun,
 * as when a prompt built in the background is fetched days later. */
function withStaleNotice(
  exported: PicksPromptExport,
): PicksPromptExport & { notice: string | null } {
  const { today, horizon, holding_until } = exported.context
  return { ...exported, notice: staleWeekNotice(today, horizon, holding_until) }
}

function tabOfHash(hash: string): RunTab {
  if (hash === '#picks-performance') return 'performance'
  if (hash === '#checks' || hash === '#saved-checks') return 'checks'
  return 'picks'
}

const EXPORT_NAME = 'picks'
/** The request a prompt built in the background was made for. */
const BACKGROUND_PROMPT_NAME = 'picksBackgroundPrompt'
/** Seconds a request keeps free besides the wait (the server's RUN_MARGIN_SECONDS). */
const PROMPT_MARGIN_SECONDS = 240
const FIRST_PASS_NAME = 'picks-first-pass'

/** What a first pass made outside the app was made for: another holding period, risk,
 * kinds of security, holdings, added tickers, additional context, or shortlist size needs
 * a new one. The notes do not (unless `withNotes`, as keys kept before version 0.5.7
 * were): the main prompt carries the notes as they are now, a shortlist of hundreds is
 * seldom changed by an edit to them, and such an edit once hid a step 2 whose article
 * batches were half pasted. */
const firstPassFingerprint = (asked: PicksRequest, withNotes = false) => ({
  profile: withNotes ? asked.profile : { ...asked.profile, notes: undefined },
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
  const background = useBackgroundPicks()
  const [typed, setForm] = useState<PicksForm>(storedPicksForm)
  // The list the tax-free ticks were for may be saved by the server, with no page open.
  const ticksDone =
    typed.untaxedRun !== '' &&
    background.data?.state === 'done' &&
    background.data.kind !== 'prompt' &&
    background.data.created_at === typed.untaxedRun
  const form = ticksDone ? withoutListTicks(typed) : typed
  useEffect(() => {
    if (ticksDone) storePicksForm(withoutListTicks(storedPicksForm()))
  }, [ticksDone])
  const [webSearch, setWebSearch] = useWebSearchChoice()
  const [wait, setWait] = useWaitChoice()
  const [progress, setProgress] = useState<AiProgress | null>(null)
  const [error, setError] = useState<unknown>(null)
  // An earlier list opened from the history, shown in place of the latest; an emailed
  // link names one with ?list=.
  const [search, setSearch] = useSearchParams()
  const [opened, setOpened] = useState<string | null>(() => search.get('list'))
  // The shown list's section, which a link to #picks-performance or #checks opens.
  const { hash } = useLocation()
  const [runTab, setRunTab] = useState<RunTab>(() => tabOfHash(hash))
  // Bumped by the automatic check's notice to open the "Run a check" options.
  const [checkAsked, setCheckAsked] = useState(0)
  // A new link's hash, followed during render rather than in an effect.
  const [linkedHash, setLinkedHash] = useState(hash)
  if (hash !== linkedHash) {
    setLinkedHash(hash)
    if (hash) setRunTab(tabOfHash(hash))
  }
  useEffect(() => {
    if (!search.has('list')) return
    // Read once, then dropped, so a reload shows what the person chose since.
    const next = new URLSearchParams(search)
    next.delete('list')
    setSearch(next, { replace: true })
  }, [search, setSearch])
  // The ticks meant for one list end once it is saved, whatever else the form says by then.
  const endListTicks = () => {
    storePicksForm(withoutListTicks(storedPicksForm()))
    setForm(withoutListTicks)
  }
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
  const sizing = picksMoney(form, withHoldings)
  const { shownHoldings, rebuilding, untaxedPortfolios, cashByAccount, moneyByAccount, newMoney } =
    sizing
  const cash = Number(form.cash)
  // Cash the last list or its checks left, beside a form that says there is none to trade.
  const noCash =
    rebuilding &&
    (cashByAccount
      ? shownHoldings.every((n) => typedDollars(form.cashBy[String(n)]) === 0)
      : typedDollars(form.cash) === 0)
  const lastChecks = usePicksChecks(
    noCash && latest.data?.context.rebuild ? (latest.data.id ?? null) : null,
  )
  const leftInCash =
    noCash && !lastChecks.isLoading ? cashLeft(latest.data, lastChecks.data?.checks) : null
  const typedFor = (typed: Record<string, string>) =>
    Object.fromEntries(shownHoldings.map((n) => [String(n), typedDollars(typed[String(n)])]))
  // What each wait would gather for these picks; worked out on the server, fetching nothing.
  // It turns on the holding period, the kinds of security, the holdings, and the tickers
  // added alone, so only they are sent: typing notes or an amount asks nothing again.
  const asked = profileOf(form)
  const planned: PicksRequest = {
    profile: { horizon: asked.horizon, asset_types: asked.asset_types },
    holdings_portfolios: shownHoldings,
    added_symbols: form.added,
    added_first: form.addedFirst,
    whole_screener: form.wholeScreener,
    shortlist_size: form.shortlist,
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
  // "All data" past the app's hour is made in the background, where the server can store
  // the keys for it; the wait sent is the one that gathers everything.
  const canBackground = background.data?.available ?? false
  const runExtras = {
    webSearch,
    firstPassSeconds: form.wholeScreener ? (firstPassEstimate.data?.first_pass_seconds ?? 0) : 0,
    background: canBackground,
  }
  const sentWait = effectiveWait(wait, waitPlans.data, canBackground)
  const allData = shownWait(wait, waitPlans.data, canBackground) === ALL_DATA
  const fullRun = allData
    ? runTime(fullPlan(waitPlans.data, canBackground) ?? undefined, waitPlans.data, runExtras)
    : null
  const inBackground = canBackground && (fullRun?.total ?? 0) > IN_APP_SECONDS
  const [keysConsent, setKeysConsent] = useState(false)
  // The prompt for Claude outside the app gathers the same data, with no writing after it:
  // when that alone outlasts a request, PyQxel's server builds it in the background too.
  const promptSeconds = allData
    ? (fullPlan(waitPlans.data, canBackground)?.estimated_seconds ?? 0)
    : 0
  const promptInBackground = canBackground && promptSeconds > IN_APP_SECONDS - PROMPT_MARGIN_SECONDS
  const promptReady =
    background.data?.kind === 'prompt' &&
    background.data.state === 'done' &&
    Boolean(background.data.prompt_ready)
  const [promptConsent, setPromptConsent] = useState(false)
  // A prompt built in the background is offered whatever the form says now, since it holds
  // what was asked when it was built; the person may make one from the form instead.
  const builtPrompt = background.data?.kind === 'prompt' ? background.data : null
  const builtRequest = useBackgroundRequest(builtPrompt)
  const [skipBuilt, setSkipBuilt] = useState(false)
  // Once a list is saved from it, it is no longer offered as ready, unless the form still
  // needs a prompt built in the background, which it remains.
  const builtUsed = usePromptUsed(builtPrompt)
  const useBuilt = promptInBackground || (promptReady && !skipBuilt && !builtUsed)
  // A prompt being built in the background, or built and chosen, holds its own first pass,
  // so no edit to the form locks its step 2 behind step 1.
  const builtHolds =
    builtPrompt !== null &&
    !builtUsed &&
    (backgroundGoing(builtPrompt) || (promptReady && !skipBuilt))
  // Until the wait plans answer, whether the prompt must be built in the background is not
  // known, so no prompt is offered that might be the thinner one made in the app.
  const checkingPlans = waitPlans.isPending && problem === null && !useBuilt
  const billing = useQuery({
    queryKey: BILLING_QUERY_KEY,
    queryFn: getBilling,
    enabled: inBackground || promptInBackground,
  })
  const shortfall = inBackground && creditShortfall(billing.data, 'picks') !== null

  const request = (refresh: boolean): PicksRequest => ({
    profile: moneyByAccount ? { ...profileOf(form), amount: newMoney || null } : profileOf(form),
    ...(cashByAccount ? { cash_by_portfolio: typedFor(form.cashBy) } : {}),
    ...(moneyByAccount ? { amount_by_portfolio: typedFor(form.amountBy) } : {}),
    web_search: webSearch,
    wait_seconds: sentWait,
    holdings_portfolios: shownHoldings,
    rebuild: rebuilding,
    ...(rebuilding && form.followPortfolio ? { follow_portfolio: true } : {}),
    cash_available: rebuilding && !cashByAccount && Number.isFinite(cash) && cash > 0 ? cash : 0,
    // With portfolios shown, each says for itself; the one box is for new money alone.
    untaxed_account: shownHoldings.length === 0 && form.untaxed,
    untaxed_portfolios: untaxedPortfolios,
    added_symbols: form.added,
    added_first: form.addedFirst,
    extra_context: contextForRequest(extra),
    whole_screener: form.wholeScreener,
    shortlist_size: form.shortlist,
    ...(form.automaticChecks ? { automatic_checks: true } : {}),
    refresh,
  })
  const keepLatest = (result: PicksResponse) => {
    queryClient.setQueryData(LATEST_PICKS_KEY, result)
    void queryClient.invalidateQueries({ queryKey: PICKS_LIST_KEY })
    if (result.id) void queryClient.invalidateQueries({ queryKey: checksKey(result.id) })
    setOpened(null)
    setRunTab('picks')
    endListTicks()
  }

  // A list made in the background: the request goes to the nightly job, and Your Picks
  // says where it stands until it is done.
  const writeInBackground = async () => {
    setError(null)
    try {
      const started = await startBackgroundPicks({
        request: request(true),
        estimated_seconds: fullRun?.total ?? null,
      })
      queryClient.setQueryData(BACKGROUND_PICKS_KEY, started)
      change({ untaxedRun: form.untaxedNow.length > 0 ? (started.created_at ?? '') : '' })
      setKeysConsent(false)
      navigate('/picks')
      document.scrollingElement?.scrollTo?.({ top: 0 })
    } catch (failure) {
      setError(failure)
    }
  }

  const buildPromptInBackground = async () => {
    setError(null)
    const asked: PicksRequest = {
      ...request(false),
      first_pass: keptFirstPass,
      outside_articles: articleWriter === 'outside',
    }
    try {
      queryClient.setQueryData(
        BACKGROUND_PICKS_KEY,
        await startBackgroundPicks({
          request: asked,
          estimated_seconds: promptSeconds,
          kind: 'prompt',
        }),
      )
      // Kept so the pasted answer is saved with what it was asked for.
      keepExport(BACKGROUND_PROMPT_NAME, asked)
      if (typed.untaxedRun) change({ untaxedRun: '' })
      setPromptConsent(false)
      setSkipBuilt(false)
    } catch (failure) {
      setError(failure)
    }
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
  const firstPassKept = keptExport<{ key: string; notes?: string | null }>(FIRST_PASS_NAME)
  const keptFirstPass =
    firstPass &&
    firstPassKept &&
    [firstPassKey, JSON.stringify(firstPassFingerprint(request(false), true))].includes(
      firstPassKept.key,
    )
      ? firstPass
      : null
  // Notes edited since the first pass are carried by the main prompt; the shortlist stays.
  const notesNow = request(false).profile?.notes ?? null
  const notesChanged =
    keptFirstPass !== null && firstPassKept?.notes !== undefined && firstPassKept.notes !== notesNow
  const keepFirstPass = (result: FirstPassResult | null) => {
    keepExport(FIRST_PASS_NAME, result ? { key: firstPassKey, result, notes: notesNow } : null)
    setFirstPass(result)
  }

  // Outside the app, the news articles may be written up there too, in chats of their own
  // before the main prompt; the choice is remembered.
  const hasAnthropicKey = Boolean(providerKeys().anthropic)
  const [articleWriter, setArticleWriter] = useState<ArticleWriter>(() => storedArticleWriter())
  const chooseArticleWriter = (writer: ArticleWriter) => {
    setArticleWriter(writer)
    storeArticleWriter(writer)
  }
  // A prompt whose articles are still to be written up, and the answers pasted for them.
  const [articleStep, setArticleStep] = useState<{
    exported: PicksPromptExport
    request: PicksRequest
    built: boolean
  } | null>(null)
  const [articleAnswers, setArticleAnswers] = useState<Record<number, string>>({})
  const stepped = (exported: PicksPromptExport, asked: PicksRequest, built: boolean) => {
    const pending = Boolean(exported.outside_articles?.pending)
    setArticleStep(pending ? { exported, request: asked, built } : null)
    setArticleAnswers({})
    return {
      ...withStaleNotice(exported),
      pending,
      stepNote: completedNote(exported.outside_articles),
    }
  }
  const buildWithArticles = async (
    answers: ArticleAnswer[],
    effort: OutsideEffort | null,
    finish: (next: ExportedPrompt) => void,
  ) => {
    if (!articleStep) return
    setArticleAnswers(Object.fromEntries(answers.map((a) => [a.number, a.response])))
    const { exported, request: asked, built } = articleStep
    const made = await importArticleWriteUps(
      built
        ? { background: true, answers, effort_used: effort }
        : {
            request: asked,
            context: exported.context,
            jobs: exported.outside_articles?.jobs ?? [],
            answers,
            effort_used: effort,
          },
    )
    keepExport(EXPORT_NAME, { request: asked, context: made.context, usage: made.usage, built })
    // The server keeps the finished prompt, so its notice says no articles are left to do.
    if (built)
      queryClient.setQueryData<BackgroundPicksStatus>(
        BACKGROUND_PICKS_KEY,
        (status) => status && { ...status, articles_pending: false },
      )
    finish({
      ...withStaleNotice(made),
      pending: false,
      stepNote: completedNote(made.outside_articles),
    })
  }

  // Outside the app: the prompt's data is kept so the pasted answer is saved with it.
  const getPrompt = async () => {
    if (useBuilt) {
      // The prompt PyQxel's server built with all the data, in place of one made now.
      const exported = await getBackgroundPrompt()
      // What it was built with: from the server, which every device can ask, or as kept
      // where it was started.
      const asked =
        (await getBackgroundRequest().catch(() => null)) ??
        keptExport<PicksRequest>(BACKGROUND_PROMPT_NAME) ??
        request(false)
      keepExport(EXPORT_NAME, {
        request: asked,
        context: exported.context,
        usage: exported.usage,
        built: true,
      })
      // Fetched, so Your Picks need not say it is ready any more.
      endBackgroundNote(builtPrompt)
      return stepped(exported, asked, true)
    }
    const asked: PicksRequest = {
      ...request(false),
      first_pass: keptFirstPass,
      outside_articles: articleWriter === 'outside',
    }
    try {
      const exported = await exportPicksPrompt(asked)
      keepExport(EXPORT_NAME, { request: asked, context: exported.context, usage: exported.usage })
      return stepped(exported, asked, false)
    } catch (failure) {
      // The whole screener needs its first pass first, unless the leaders cover it all.
      if (failure instanceof ApiError && failure.status === 409)
        throw new Error('Make the first pass in step 1 first.')
      throw failure
    }
  }
  const pasteAnswer = async (response: string, effort: OutsideEffort | null) => {
    const kept = keptExport<{
      request: PicksRequest
      context: PicksContext
      usage?: PicksUsage | null
      built?: boolean
    }>(EXPORT_NAME)
    if (!kept) throw new Error('Get the prompt first: the answer is saved with its data.')
    keepLatest(
      await importPicks({
        request: kept.request,
        context: kept.context,
        usage: kept.usage ?? null,
        effort_used: effort,
        response,
      }),
    )
    if (kept.built) markPromptUsed(builtPrompt)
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
    form.risk === 'unset' ? null : `${PICKS_RISKS.find((r) => r.value === form.risk)?.label} risk`,
    PICKS_KINDS.find((k) => k.value === form.kinds)?.label,
    sizingSummary,
    webSearch ? 'web search on' : 'web search off',
    form.automaticChecks ? 'checked each evening' : null,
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
        <BackgroundPicksNotice
          onOpen={(id) => {
            setOpened(id === latest.data?.id ? null : id)
            setRunTab('picks')
          }}
        />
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
            <div className="filter-row" style={{ alignItems: 'center' }}>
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
                  {shown?.id && (
                    <div className="run-check-controls">
                      <AutomaticChecksSwitch id={shown.id} />
                      <FollowSwitch picks={shown} />
                      <RunCheckButton
                        id={shown.id}
                        openSignal={checkAsked}
                        onDone={() => setRunTab('checks')}
                      />
                    </div>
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
            <PicksRun
              response={shown}
              tab={runTab}
              onTab={setRunTab}
              onCheck={() => setCheckAsked((count) => count + 1)}
              onDelete={shown.id ? remove : undefined}
              extra={extra}
              onExtra={setExtra}
              orderReview={orderReview}
              units={form.units}
              onUnits={(units) => change({ units })}
              benchmark={benchmark}
              onBenchmark={chooseBenchmark}
              scope={shown.id ? scopeOf(shown.id, scope, scopeOthers) : scope}
              onScope={(next) => shown.id && chooseListScope(shown.id, next)}
              nextOpen={shown.id ? nextOpen.includes(shown.id) : false}
              onNextOpen={(on) => shown.id && setNextOpen(storeNextOpen(nextOpen, shown.id, on))}
              onOrderReview={setOrderReview}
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
          performance={!shown?.id || runTab === 'performance'}
          onPerformance={() => {
            setRunTab('performance')
            document.getElementById('picks')?.scrollIntoView?.({ behavior: 'smooth' })
          }}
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

      <PicksGoalCard
        form={form}
        change={change}
        writing={writing}
        problem={problem}
        holdingsHint={withHoldings.length > 0 && form.holdings.length === 0}
        taxedRebuild={
          sizing.rebuilding &&
          sizing.shownHoldings.some((n) => !sizing.untaxedPortfolios.includes(n))
        }
      />
      <PicksMoneyCard
        form={form}
        change={change}
        writing={writing}
        withHoldings={withHoldings}
        sizing={sizing}
        leftInCash={leftInCash}
      />
      <PicksSourcesCard
        form={form}
        change={change}
        writing={writing}
        request={() => request(false)}
        planned={planned}
      />
      <PicksResearchCard
        writing={writing}
        webSearch={webSearch}
        onWebSearch={setWebSearch}
        wait={wait}
        onWait={setWait}
        plans={waitPlans.data}
        extra={extra}
        onExtra={setExtra}
        firstPassSeconds={runExtras.firstPassSeconds}
        background={canBackground}
      />

      {inBackground && !writing && (
        <BackgroundConsent
          checked={keysConsent}
          onChange={setKeysConsent}
          going={backgroundGoing(background.data)}
          shortfall={shortfall}
        />
      )}
      {/* Kept in view for the usual run; a run in the background is a choice to come to,
          not to be followed by, since Claude outside the app is the way recommended for it. */}
      <div
        className={inBackground && !writing ? 'action-bar static' : 'action-bar'}
        role="region"
        aria-label="Get Claude’s Picks"
      >
        <p className="action-bar-summary">
          <span className="visually-hidden">Asking for: </span>
          {askSummary.join(' · ')}
        </p>
        {writing ? (
          <button type="button" className="button" onClick={() => abort.current?.abort()}>
            Cancel
          </button>
        ) : inBackground ? (
          <button
            type="button"
            className="button primary"
            disabled={cannotWrite || !keysConsent || backgroundGoing(background.data)}
            onClick={() => void writeInBackground()}
          >
            Make picks in the background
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
        id="outside-claude"
        getPrompt={getPrompt}
        onPaste={pasteAnswer}
        opening={PICKS_OPENING}
        openingInfo={webSearch ? 'picksOutsideSearches' : undefined}
        askEffort
        keepAs={EXPORT_NAME}
        saveLabel="Save picks"
        disabled={
          writing || problem !== null || (promptInBackground && !promptReady) || checkingPlans
        }
        promptLabel={useBuilt ? 'Get the prompt built in the background' : undefined}
        promptStep={(_, finish) =>
          articleStep?.exported.outside_articles && (
            <OutsideArticles
              plan={articleStep.exported.outside_articles}
              initial={articleAnswers}
              keepAs="picks"
              onBuild={(answers, effort) => buildWithArticles(answers, effort, finish)}
            />
          )
        }
        beforePrompt={
          <div className="stack" style={{ gap: 8 }}>
            {(!useBuilt || promptInBackground) && (
              <ArticleWriterChoice
                value={articleWriter}
                onChange={chooseArticleWriter}
                hasKey={hasAnthropicKey}
              />
            )}
            {(promptInBackground || (builtPrompt && !builtUsed) || checkingPlans) && (
              <div className="stack" style={{ gap: 8 }}>
                {checkingPlans && (
                  <p className="disclaimer" role="status" style={{ margin: 0 }}>
                    Checking how much data this needs…
                  </p>
                )}
                {promptInBackground && (
                  <>
                    <ol className="outside-order" aria-label="The steps outside the app">
                      {form.wholeScreener && <li>Make the first pass in step 1.</li>}
                      <li>
                        Tick the box below and build the prompt in the background: PyQxel gathers
                        all the data on its server, which takes hours.
                      </li>
                      <li>
                        When it is ready, get it here, copy it into a new chat, and paste Claude’s
                        answer below.
                      </li>
                    </ol>
                    <BackgroundConsent
                      prompt
                      checked={promptConsent}
                      onChange={setPromptConsent}
                      going={backgroundGoing(background.data)}
                      shortfall={creditShortfall(billing.data, 'picks') !== null}
                    />
                    <div className="filter-row" style={{ alignItems: 'center' }}>
                      <button
                        type="button"
                        className="button primary small"
                        disabled={
                          !promptConsent ||
                          backgroundGoing(background.data) ||
                          problem !== null ||
                          (form.wholeScreener && keptFirstPass === null)
                        }
                        onClick={() => void buildPromptInBackground()}
                      >
                        Build the prompt in the background
                      </button>
                    </div>
                  </>
                )}
                {builtPrompt && !builtUsed && (
                  <BuiltPromptNote
                    status={builtPrompt}
                    ready={promptReady}
                    chosen={useBuilt}
                    onChoose={promptInBackground ? undefined : (built) => setSkipBuilt(!built)}
                    holds={
                      builtRequest.data &&
                      portfolios.data && (
                        <PromptHolds
                          asked={builtRequest.data}
                          now={request(false)}
                          portfolios={portfolios.data.portfolios}
                        />
                      )
                    }
                  />
                )}
              </div>
            )}
          </div>
        }
        webSearch={webSearch}
        waitingForFirstStep={
          form.wholeScreener &&
          keptFirstPass === null &&
          firstPassEstimate.data?.needed !== false &&
          !builtHolds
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
              madeNote={
                notesChanged
                  ? 'Your notes changed after this first pass: the main prompt uses the new ones. Make it again only if they should change the shortlist.'
                  : undefined
              }
              disabled={writing || problem !== null}
            />
          ) : undefined
        }
      />

      <PicksSchedule request={() => request(false)} />
    </div>
  )
}
