import { useEffect, useId, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { NO_PROGRESS, readAiStream, type AiProgress } from '../api/aiStream'
import {
  estimateReviewFirstPass,
  exportPortfolioPrompt,
  exportReviewFirstPassPrompts,
  importReviewFirstPass,
  deletePortfolioReview,
  getPortfolioReview,
  getReviewWaitPlans,
  getUniverseStatus,
  getStoredPortfolioReview,
  importPortfolioReview,
  importReviewArticleWriteUps,
  streamPortfolioReview,
} from '../api/endpoints'
import { ApiError } from '../api/client'
import type {
  AccountGoals,
  AccountPlan,
  ArticleAnswer,
  PortfolioPromptExport,
  FirstPassResult,
  GroupMode,
  InvestorProfile,
  PortfolioSummary,
  PortfolioContext,
  PortfolioAnalysisRequest,
  PortfolioAnalysisResponse,
  PlannedTrade,
  RebalancePlan,
  TargetPosition,
} from '../api/types'
import { dateTime, listed, money, number, percent } from '../lib/format'
import { keepExport, keptExport } from '../lib/exportedPrompts'
import { readStored, writeStored } from '../lib/storage'
import { useReportView } from '../lib/reportView'
import { reviewAskedFor } from '../lib/askedFor'
import { SAVED_REVIEWS_KEY } from '../lib/savedReviews'
import { modelName, writtenOutside } from '../lib/modelName'
import { effectiveWait, useWaitChoice } from '../lib/waitForData'
import {
  candidatesRequest,
  storedReviewCandidates,
  storeReviewCandidates,
  type ReviewCandidatesForm,
} from '../lib/reviewCandidates'
import { ReviewCandidatesField } from './ReviewCandidatesField'
import { useWebSearchChoice } from '../lib/webSearch'
import { useBriefArticlesChoice } from '../lib/briefArticles'
import { BriefArticlesOption } from './BriefArticles'
import { badgeTone, SEVERITY_ORDER, SEVERITY_TONE } from '../lib/tones'
import { ContributionLimitsNote } from './AccountSettings'
import type { OutsideEffort } from '../lib/outsideClaude'
import { contextForRequest, useAdditionalContext } from '../lib/additionalContext'
import { ExternalClaude, type ExportedPrompt } from './ExternalClaude'
import { ArticleWriterChoice, OutsideArticles } from './OutsideArticles'
import {
  completedNote,
  storeArticleWriter,
  storedArticleWriter,
  type ArticleWriter,
} from '../lib/outsideArticles'
import { FirstPassOutside } from './FirstPassOutside'
import { accountTypeLabel, CAPPED_ACCOUNT_TYPES } from '../lib/accounts'
import { NoAnthropicKey } from './NoAnthropicKey'
import { providerKeys } from '../lib/providerKeys'
import { ErrorNotice, Notice } from './Notice'
import { PresetOrCustom } from './PresetOrCustom'
import {
  AskedFor,
  FinePrint,
  FullText,
  LevelMeter,
  Paragraph,
  PointColumn,
  ReportHeading,
  ReportTabs,
  ReportViewToggle,
  RiskCards,
  Summary,
  TextPoints,
  TextRisks,
  Verdict,
  type Tab,
} from './ReportParts'
import { paragraphs } from '../lib/reportText'
import { Segmented } from './Segmented'
import { Stat } from './Stat'
import { InfoTip } from './InfoTip'
import { SavedReviews } from './SavedReviews'
import { WaitingNote } from './WaitingNote'
import { AiProgressDetail, ReportSources, WebSources } from './WebSearch'
import { Link } from 'react-router'
import { AiOptions } from './AiOptions'
import { Card } from '../components/Card'

type Period = NonNullable<PortfolioAnalysisRequest['period']>

/** The usual windows of price history, in months, and the period each is asked for as. */
const HISTORY_PRESETS = [
  { value: 12, label: '1 year' },
  { value: 24, label: '2 years' },
  { value: 60, label: '5 years' },
] as const
const PRESET_PERIOD: Record<number, Period> = { 12: '1y', 24: '2y', 60: '5y' }
const PERIOD_MONTHS: Record<Period, number> = { '1y': 12, '2y': 24, '5y': 60, '10y': 120 }

/** A custom window's limits in months, as the API allows. */
const MIN_HISTORY_MONTHS = 12
const MAX_HISTORY_MONTHS = 120

/** The window a request covers: a preset period, or a custom number of months. */
const historyRequest = (
  months: number,
): Pick<PortfolioAnalysisRequest, 'period' | 'history_months'> =>
  PRESET_PERIOD[months] ? { period: PRESET_PERIOD[months] } : { history_months: months }

/** How much price history a review was written from, in words. */
function historyLabel(response: { period: Period; history_months?: number | null }): string {
  const months = response.history_months ?? PERIOD_MONTHS[response.period]
  if (months % 12 === 0) return `${months / 12} year${months === 12 ? '' : 's'}`
  return `${months} months`
}

/** A share count: whole numbers as they are, fractions to four places. */
/** A share count as brokers take it: whole, or a fraction to four decimals, e.g. 1,204.0625. */
const shareCount = (shares: number) =>
  shares.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 4 })

const FRACTIONAL_KEY = 'pyqxel.fractionalShares'
const ROUND_KEY = 'pyqxel.roundShares'

type Risk = NonNullable<InvestorProfile['risk_tolerance']> | 'unset'

/** Whether a horizon is typed in months, for money needed within a year or two, or years. */
type HorizonUnit = 'months' | 'years'

/** A horizon in years, as the review takes it: 6 months is 0.5. */
function inYears(amount: number, unit: HorizonUnit): number {
  return unit === 'years' ? amount : Math.round((amount / 12) * 10_000) / 10_000
}

const RISKS: { value: Risk; label: string }[] = [
  { value: 'unset', label: 'Not set' },
  { value: 'conservative', label: 'Conservative' },
  { value: 'moderate', label: 'Moderate' },
  { value: 'aggressive', label: 'Aggressive' },
]

type Scope = 'one' | 'group'

const SCOPES: { value: Scope; label: string }[] = [
  { value: 'one', label: 'This portfolio' },
  { value: 'group', label: 'Several together' },
]

const MODES: { value: GroupMode; label: string }[] = [
  { value: 'combined', label: 'As one portfolio' },
  { value: 'separate', label: 'Each with its own plan' },
]

type GoalsMode = 'shared' | 'each'

const GOALS: { value: GoalsMode; label: string }[] = [
  { value: 'shared', label: 'Same goals for all' },
  { value: 'each', label: 'Goals for each account' },
]

/** One account's own goals and cash in a review of several, as typed. */
interface AccountDraft {
  risk: Risk
  horizon: string
  horizonUnit: HorizonUnit
  notes: string
  cash: string
}

const NO_ACCOUNT: AccountDraft = {
  risk: 'unset',
  horizon: '',
  horizonUnit: 'years',
  notes: '',
  cash: '',
}

/** Which portfolios are reviewed together and how, kept with the account. */
interface KeptGroup {
  scope: Scope
  members: number[]
  mode: GroupMode
  goals: GoalsMode
  accounts: Record<string, AccountDraft>
}

const GROUP_KEY = 'pyqxel.reviewGroup'

function keptGroup(): KeptGroup {
  const empty: KeptGroup = {
    scope: 'one',
    members: [],
    mode: 'combined',
    goals: 'shared',
    accounts: {},
  }
  try {
    const kept = JSON.parse(readStored(GROUP_KEY) ?? 'null') as Partial<KeptGroup> | null
    if (!kept || typeof kept !== 'object') return empty
    return {
      scope: kept.scope === 'group' ? 'group' : 'one',
      members: Array.isArray(kept.members)
        ? kept.members.filter((n): n is number => Number.isInteger(n))
        : [],
      mode: kept.mode === 'separate' ? 'separate' : 'combined',
      goals: kept.goals === 'each' ? 'each' : 'shared',
      accounts:
        kept.accounts && typeof kept.accounts === 'object'
          ? Object.fromEntries(
              Object.entries(kept.accounts).map(([number, draft]) => [
                number,
                { ...NO_ACCOUNT, ...(draft as Partial<AccountDraft>) },
              ]),
            )
          : {},
    }
  } catch {
    return empty
  }
}

/** What the person last told the review about themselves, kept with their account so it
 * need not be typed again. */
const PROFILE_KEY = 'pyqxel.reviewProfile'
const WITH_PICKS_KEY = 'pyqxel.reviewWithPicks'

interface KeptProfile {
  months: number
  risk: Risk
  horizon: string
  horizonUnit: HorizonUnit
  cash: string
  notes: string
}

const NO_PROFILE: KeptProfile = {
  months: 12,
  risk: 'unset',
  horizon: '',
  horizonUnit: 'years',
  cash: '',
  notes: '',
}

function keptProfile(): KeptProfile {
  try {
    const kept = JSON.parse(readStored(PROFILE_KEY) ?? 'null') as Partial<KeptProfile> | null
    if (!kept || typeof kept !== 'object') return NO_PROFILE
    return {
      months:
        Number.isInteger(kept.months) &&
        kept.months! >= MIN_HISTORY_MONTHS &&
        kept.months! <= MAX_HISTORY_MONTHS
          ? kept.months!
          : NO_PROFILE.months,
      risk: RISKS.some((risk) => risk.value === kept.risk) ? kept.risk! : NO_PROFILE.risk,
      horizon: typeof kept.horizon === 'string' ? kept.horizon : '',
      horizonUnit: kept.horizonUnit === 'months' ? 'months' : 'years',
      cash: typeof kept.cash === 'string' ? kept.cash : '',
      notes: typeof kept.notes === 'string' ? kept.notes : '',
    }
  } catch {
    return NO_PROFILE
  }
}

/**
 * Claude's review of the saved portfolio, or of every one together: the latest one stored, and
 * writing a new one, billed to the account's own Anthropic key, so one is only written
 * when asked for.
 */
export function PortfolioReviewCard({
  portfolio,
  hasHoldings,
  portfolios = [],
  stale,
}: {
  /** Which saved portfolio to review. */
  portfolio: number
  hasHoldings: boolean
  /** Every portfolio slot, for choosing several to review together. */
  portfolios?: PortfolioSummary[]
  stale: boolean
}) {
  const queryClient = useQueryClient()
  const [group, setGroup] = useState(keptGroup)
  const keepGroup = (next: Partial<KeptGroup>) => {
    const merged = { ...group, ...next }
    setGroup(merged)
    writeStored(GROUP_KEY, JSON.stringify(merged))
  }
  const eligible = portfolios.filter((p) => p.holdings > 0)
  const eligibleNumbers = eligible.map((p) => p.portfolio)
  const picked = group.members.filter((n) => eligibleNumbers.includes(n))
  // Until some are chosen, every portfolio with holdings is.
  const members = (picked.length > 0 ? picked : eligibleNumbers).sort((a, b) => a - b)
  const grouped = eligible.length > 1 && group.scope === 'group'
  const mode = group.mode
  const separate = grouped && mode === 'separate'
  const each = separate && group.goals === 'each'
  const draftFor = (number: number): AccountDraft => group.accounts[number] ?? NO_ACCOUNT
  const editAccount = (number: number, next: Partial<AccountDraft>) =>
    keepGroup({ accounts: { ...group.accounts, [number]: { ...draftFor(number), ...next } } })
  const toggleMember = (number: number, on: boolean) => {
    const next = on ? [...new Set([...members, number])] : members.filter((n) => n !== number)
    keepGroup({ members: next })
  }
  const nameOf = (number: number) =>
    portfolios.find((p) => p.portfolio === number)?.name ?? `Portfolio ${number}`
  const reviewed = grouped ? members : [portfolio]
  const capped = portfolios.some(
    (p) =>
      reviewed.includes(p.portfolio) && p.account_type && CAPPED_ACCOUNT_TYPES.has(p.account_type),
  )
  // Reviews are stored per portfolio, and those of several together apart from any one,
  // unless each was given its own plan, which then counts as each one's latest.
  const reviewKey = grouped
    ? ['portfolio-review', 'group', mode, members.join(',')]
    : ['portfolio-review', portfolio]
  const exportKey = grouped
    ? `portfolio-group-${mode}-${members.join('-')}`
    : `portfolio-${portfolio}`
  const [kept, setKept] = useState(keptProfile)
  const { months, risk, horizon, horizonUnit, cash, notes } = kept
  const keep = (next: Partial<KeptProfile>) => {
    const merged = { ...kept, ...next }
    setKept(merged)
    writeStored(PROFILE_KEY, JSON.stringify(merged))
  }
  const setMonths = (value: number) => keep({ months: value })
  const setRisk = (value: Risk) => keep({ risk: value })
  const setHorizon = (value: string) => keep({ horizon: value })
  const setHorizonUnit = (value: HorizonUnit) => keep({ horizonUnit: value })
  const setCash = (value: string) => keep({ cash: value })
  const setNotes = (value: string) => keep({ notes: value })
  const idBase = useId()
  const [webSearch, setWebSearch] = useWebSearchChoice()
  const [briefArticles, setBriefArticles] = useBriefArticlesChoice()
  // Outside the app, the news articles may be written up there too, in chats of their own
  // before the review's; the choice is remembered, and shared with the picks.
  const [articleWriter, setArticleWriter] = useState<ArticleWriter>(storedArticleWriter)
  const chooseArticleWriter = (writer: ArticleWriter) => {
    setArticleWriter(writer)
    storeArticleWriter(writer)
  }
  // A prompt whose articles are still to be written up, and the answers pasted for them.
  const [articleStep, setArticleStep] = useState<{
    exported: PortfolioPromptExport
    request: PortfolioAnalysisRequest
  } | null>(null)
  const [articleAnswers, setArticleAnswers] = useState<Record<number, string>>({})
  const [wait, setWait] = useWaitChoice()
  // Most brokers trade fractions of a share now; the choice is remembered in this browser.
  const [fractional, setFractional] = useState(() => readStored(FRACTIONAL_KEY) !== 'off')
  // Whether the review sees the latest Claude's Picks: on until turned off.
  const [withPicks, setWithPicks] = useState(() => readStored(WITH_PICKS_KEY) !== 'off')
  const [roundShares, setRoundShares] = useState(() => readStored(ROUND_KEY) !== 'off')
  const [progress, setProgress] = useState<AiProgress | null>(null)
  const [error, setError] = useState<unknown>(null)
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => abort.current?.abort(), [])

  const [extra, setExtra] = useAdditionalContext('review')
  // Screener candidates to suggest buying: off until turned on, remembered for the account.
  const [offer, setOffer] = useState(storedReviewCandidates)
  const keepOffer = (next: ReviewCandidatesForm) => {
    setOffer(next)
    storeReviewCandidates(next)
  }
  const sectorList = useQuery({
    queryKey: ['universe-status'],
    queryFn: getUniverseStatus,
    enabled: offer.on,
  })
  const candidates = candidatesRequest(offer, sectorList.data?.sectors ?? [])
  const latest = useQuery({
    queryKey: reviewKey,
    queryFn: () =>
      getPortfolioReview(portfolio, grouped ? { portfolios: members, mode } : undefined),
  })
  // An earlier review opened from the saved ones, in place of the latest.
  const [opened, setOpened] = useState<string | null>(null)
  const earlier = useQuery({
    queryKey: ['portfolio-review', 'stored', opened],
    queryFn: () => getStoredPortfolioReview(opened!),
    enabled: opened !== null,
    staleTime: Infinity,
  })
  const review = opened !== null ? (earlier.data ?? null) : (latest.data ?? null)
  const removeReview = async (id: string) => {
    setError(null)
    try {
      await deletePortfolioReview(id)
      if (id === opened) setOpened(null)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: SAVED_REVIEWS_KEY }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-review'] }),
      ])
    } catch (failure) {
      setError(failure)
    }
  }

  const profile = (): InvestorProfile => ({
    risk_tolerance: risk === 'unset' ? null : risk,
    horizon_years: horizon.trim() ? inYears(Number(horizon), horizonUnit) : null,
    cash_to_invest: cash.trim() ? Number(cash) : 0,
    notes: notes.trim() || null,
    fractional_shares: fractional,
    round_shares: roundShares,
  })

  const accountGoals = (number: number): AccountGoals => {
    const draft = draftFor(number)
    return {
      portfolio: number,
      cash_available: draft.cash.trim() ? Number(draft.cash) : 0,
      ...(each
        ? {
            risk_tolerance: draft.risk === 'unset' ? null : draft.risk,
            horizon_years: draft.horizon.trim()
              ? inYears(Number(draft.horizon), draft.horizonUnit)
              : null,
            notes: draft.notes.trim() || null,
          }
        : {}),
    }
  }
  const scopeRequest = (): PortfolioAnalysisRequest =>
    grouped
      ? {
          portfolios: members,
          group_mode: mode,
          accounts: separate ? members.map(accountGoals) : [],
        }
      : { portfolio }
  const keepResult = (result: PortfolioAnalysisResponse) => {
    queryClient.setQueryData(reviewKey, result)
    setOpened(null)
    void queryClient.invalidateQueries({ queryKey: SAVED_REVIEWS_KEY })
    // A review giving each account its own plan is each one's latest too.
    if (result.group_mode === 'separate') {
      for (const number of result.portfolios ?? []) {
        void queryClient.invalidateQueries({ queryKey: ['portfolio-review', number] })
      }
    }
  }

  // What each wait would gather for this review; worked out on the server, fetching nothing.
  // It turns on which holdings are reviewed, the picks, and the horizon alone, so only they
  // are sent: typing notes or cash asks nothing again.
  const planned: PortfolioAnalysisRequest = {
    ...(grouped ? { portfolios: members, group_mode: mode } : { portfolio }),
    profile: { horizon_years: profile().horizon_years },
    include_picks: withPicks,
    candidates,
  }
  const waitPlans = useQuery({
    queryKey: ['review-wait-plans', planned],
    queryFn: () => getReviewWaitPlans(planned),
    staleTime: 60_000,
  })

  // Outside the app, weighing the whole screener for the candidates takes a first pass
  // first; its shortlist is kept in this browser, with what it was made for.
  const firstPassName = `${exportKey}-first-pass`
  const firstPassRequest = (): PortfolioAnalysisRequest => ({
    ...scopeRequest(),
    profile: profile(),
    candidates,
    extra_context: contextForRequest(extra),
  })
  // The notes are left out, as for the picks: the review's prompt carries them as they are
  // now, and an edit to them should not undo a shortlist made in several chats. Keys kept
  // before version 0.5.7 held them, and are still taken.
  const firstPassFingerprint = (withNotes: boolean) =>
    JSON.stringify({
      scope: scopeRequest(),
      risk: profile().risk_tolerance,
      horizon: profile().horizon_years,
      notes: withNotes ? profile().notes : undefined,
      candidates,
      extra: contextForRequest(extra),
    })
  const firstPassKey = firstPassFingerprint(false)
  const [firstPass, setFirstPass] = useState<FirstPassResult | null>(
    () => keptExport<{ key: string; result: FirstPassResult }>(firstPassName)?.result ?? null,
  )
  const firstPassKept = keptExport<{ key: string }>(firstPassName)?.key
  const keptFirstPass =
    firstPass &&
    firstPassKept !== undefined &&
    [firstPassKey, firstPassFingerprint(true)].includes(firstPassKept)
      ? firstPass
      : null
  const keepFirstPass = (result: FirstPassResult | null) => {
    keepExport(firstPassName, result ? { key: firstPassKey, result } : null)
    setFirstPass(result)
  }
  const plannedFirstPass: PortfolioAnalysisRequest = {
    ...(grouped ? { portfolios: members, group_mode: mode } : { portfolio }),
    profile: { horizon_years: profile().horizon_years, risk_tolerance: profile().risk_tolerance },
    candidates,
  }

  // The first pass's time, shared with the whole-screener option's own estimate.
  const wholeScreener = candidates?.whole_screener ?? false
  const firstPassEstimate = useQuery({
    queryKey: ['first-pass-estimate', plannedFirstPass],
    queryFn: () => estimateReviewFirstPass(plannedFirstPass),
    enabled: wholeScreener,
    staleTime: 5 * 60_000,
  })

  // Outside the app: the prompt's data is kept so the pasted answer is saved with it.
  const getPrompt = async () => {
    const request: PortfolioAnalysisRequest = {
      ...scopeRequest(),
      ...historyRequest(months),
      profile: profile(),
      web_search: webSearch,
      ...(briefArticles ? { brief_articles: true } : {}),
      wait_seconds: effectiveWait(wait, waitPlans.data),
      include_picks: withPicks,
      candidates: candidates && { ...candidates, first_pass: keptFirstPass },
      extra_context: contextForRequest(extra),
      outside_articles: articleWriter === 'outside',
    }
    try {
      const exported = await exportPortfolioPrompt(request)
      keepExport(exportKey, { request, context: exported.context })
      const pending = Boolean(exported.outside_articles?.pending)
      setArticleStep(pending ? { exported, request } : null)
      setArticleAnswers({})
      return { ...exported, pending, stepNote: completedNote(exported.outside_articles) }
    } catch (failure) {
      // The whole screener needs its first pass first, unless the candidates cover it.
      if (failure instanceof ApiError && failure.status === 409)
        throw new Error('Make the first pass in step 1 first.')
      throw failure
    }
  }
  const buildWithArticles = async (
    answers: ArticleAnswer[],
    effort: OutsideEffort | null,
    finish: (next: ExportedPrompt) => void,
  ) => {
    if (!articleStep) return
    setArticleAnswers(Object.fromEntries(answers.map((a) => [a.number, a.response])))
    const { exported, request } = articleStep
    const made = await importReviewArticleWriteUps({
      request,
      context: exported.context,
      jobs: exported.outside_articles?.jobs ?? [],
      answers,
      effort_used: effort,
    })
    keepExport(exportKey, { request, context: made.context })
    finish({ ...made, pending: false, stepNote: completedNote(made.outside_articles) })
  }
  const pasteAnswer = async (response: string, effort: OutsideEffort | null) => {
    const kept = keptExport<{ request: PortfolioAnalysisRequest; context: PortfolioContext }>(
      exportKey,
    )
    if (!kept) throw new Error('Get the prompt first: the answer is saved with its data.')
    keepResult(await importPortfolioReview({ ...kept, effort_used: effort, response }))
  }

  const write = async () => {
    const controller = new AbortController()
    abort.current = controller
    setError(null)
    setProgress(NO_PROGRESS)
    try {
      const response = await streamPortfolioReview(
        {
          ...scopeRequest(),
          ...historyRequest(months),
          profile: profile(),
          web_search: webSearch,
          ...(briefArticles ? { brief_articles: true } : {}),
          wait_seconds: effectiveWait(wait, waitPlans.data),
          include_picks: withPicks,
          candidates,
          extra_context: contextForRequest(extra),
          refresh:
            review !== null && (review.history_months ?? PERIOD_MONTHS[review.period]) === months,
        },
        controller.signal,
      )
      keepResult(await readAiStream<PortfolioAnalysisResponse>(response, setProgress))
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure)
    } finally {
      setProgress(null)
      abort.current = null
    }
  }

  const writing = progress !== null
  const tooFew = grouped && members.length < 2
  const blocked = !(hasHoldings || grouped) || stale || tooFew
  return (
    <Card title="AI Portfolio Review" id="ai-review">
      <div className="card-header">
        <div>
          <div className="heading-with-info">
            <h2>AI Portfolio Review</h2>
            <InfoTip topic="portfolioReview" />
          </div>
          <div className="subtitle">
            Where your risk comes from, how well the holdings diversify, and a plan with the orders
            to carry it out, weighing your latest <Link to="/picks">Claude’s Picks</Link>. Billed to
            your Anthropic key.
          </div>
        </div>
        <div className="filter-row">
          {eligible.length > 1 && (
            <div className="field">
              <span className="heading-with-info">
                What to review
                <InfoTip topic="combinedReview" />
              </span>
              <Segmented
                label="What to review"
                value={grouped ? 'group' : 'one'}
                options={SCOPES}
                onChange={(next) => keepGroup({ scope: next })}
              />
            </div>
          )}
          <div className="field">
            <span className="heading-with-info">
              Price history to measure
              <InfoTip topic="reviewHistory" />
            </span>
            <PresetOrCustom
              label="Price history to measure"
              presets={HISTORY_PRESETS}
              value={months}
              onChange={setMonths}
              min={MIN_HISTORY_MONTHS}
              max={MAX_HISTORY_MONTHS}
              unit="months of daily prices"
            />
          </div>
        </div>
      </div>

      {grouped && (
        <fieldset className="review-group">
          <legend>Portfolios to review together</legend>
          <div className="filter-row" style={{ alignItems: 'center' }}>
            {eligible.map((p) => (
              <label key={p.portfolio} className="checkbox">
                <input
                  type="checkbox"
                  checked={members.includes(p.portfolio)}
                  disabled={writing}
                  onChange={(event) => toggleMember(p.portfolio, event.target.checked)}
                />
                {p.name}
                {p.account_type && (
                  <span className="muted"> · {accountTypeLabel(p.account_type)}</span>
                )}
              </label>
            ))}
          </div>
          {tooFew && <Notice tone="warning">Choose at least two portfolios.</Notice>}
          <div className="filter-row" style={{ alignItems: 'flex-end', marginTop: 8 }}>
            <div className="field">
              <span className="heading-with-info">
                How to review them
                <InfoTip topic="groupReviewMode" />
              </span>
              <Segmented
                label="How to review them"
                value={mode}
                options={MODES}
                onChange={(next) => keepGroup({ mode: next })}
              />
            </div>
            {separate && (
              <div className="field">
                <span className="heading-with-info">
                  Goals
                  <InfoTip topic="accountGoals" />
                </span>
                <Segmented
                  label="Goals"
                  value={group.goals}
                  options={GOALS}
                  onChange={(next) => keepGroup({ goals: next })}
                />
              </div>
            )}
          </div>
        </fieldset>
      )}

      <div style={{ marginBottom: 12 }}>
        <AiOptions
          webSearch={webSearch}
          onWebSearch={setWebSearch}
          wait={wait}
          onWait={setWait}
          plans={waitPlans.data}
          context={extra}
          onContext={setExtra}
          disabled={writing}
          firstPassSeconds={wholeScreener ? (firstPassEstimate.data?.first_pass_seconds ?? 0) : 0}
        >
          <BriefArticlesOption
            checked={briefArticles}
            onChange={setBriefArticles}
            disabled={writing}
          />
        </AiOptions>
      </div>
      <ReviewCandidatesField
        form={offer}
        onChange={keepOffer}
        estimate={() => estimateReviewFirstPass(plannedFirstPass)}
        estimateKey={plannedFirstPass}
        disabled={writing}
      />
      <details style={{ marginBottom: 12 }}>
        <summary>Tailor the plan to your goals (optional)</summary>
        <div className="filter-row" style={{ marginTop: 10, alignItems: 'flex-end' }}>
          {!each && (
            <div className="field">
              <span className="heading-with-info">
                Risk tolerance
                <InfoTip topic="reviewRisk" />
              </span>
              <Segmented label="Risk tolerance" value={risk} options={RISKS} onChange={setRisk} />
            </div>
          )}
          {!each && (
            <div className="field">
              <label htmlFor={`${idBase}-horizon`}>Horizon</label>
              <div className="field-pair">
                <input
                  id={`${idBase}-horizon`}
                  type="number"
                  min={0}
                  max={horizonUnit === 'years' ? 60 : 720}
                  style={{ width: 80 }}
                  value={horizon}
                  onChange={(e) => setHorizon(e.target.value)}
                />
                <select
                  aria-label="Horizon unit"
                  value={horizonUnit}
                  onChange={(e) => setHorizonUnit(e.target.value as HorizonUnit)}
                >
                  <option value="months">months</option>
                  <option value="years">years</option>
                </select>
              </div>
            </div>
          )}
          <div className="field" style={{ width: 160 }}>
            <span className="heading-with-info">
              New cash to invest
              {separate && <span className="muted">(any account may draw on it)</span>}
            </span>
            <span className="money-input">
              <span aria-hidden="true">$</span>
              <input
                type="number"
                min={0}
                step="any"
                aria-label="New cash to invest, in dollars"
                value={cash}
                onChange={(e) => setCash(e.target.value)}
              />
            </span>
          </div>
          <label className="field" style={{ flex: 1, minWidth: 220 }}>
            <span>{each ? 'Anything else, for all of them' : 'Anything else'}</span>
            <input
              type="text"
              maxLength={1000}
              placeholder="e.g. keep AAPL; no tobacco"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={fractional}
                onChange={(e) => {
                  setFractional(e.target.checked)
                  writeStored(FRACTIONAL_KEY, e.target.checked ? null : 'off')
                }}
              />
              My broker trades fractional shares
            </label>
            <InfoTip topic="fractionalBroker" />
          </span>
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={withPicks}
                onChange={(e) => {
                  setWithPicks(e.target.checked)
                  writeStored(WITH_PICKS_KEY, e.target.checked ? null : 'off')
                }}
              />
              Let the review see my latest Claude’s Picks
            </label>
            <InfoTip topic="reviewWithPicks" />
          </span>
          {fractional && (
            <span className="heading-with-info">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={roundShares}
                  onChange={(e) => {
                    setRoundShares(e.target.checked)
                    writeStored(ROUND_KEY, e.target.checked ? null : 'off')
                  }}
                />
                Prefer whole shares or round fractions, like 3.5
              </label>
              <InfoTip topic="roundShares" />
            </span>
          )}
        </div>
        {separate && (
          <div className="stack" style={{ gap: 10, marginTop: 12 }}>
            {members.map((number) => (
              <AccountFields
                key={number}
                number={number}
                name={nameOf(number)}
                summary={portfolios.find((p) => p.portfolio === number)}
                draft={draftFor(number)}
                withGoals={each}
                onChange={(next) => editAccount(number, next)}
              />
            ))}
          </div>
        )}
        {capped && (
          <div style={{ marginTop: 12 }}>
            <ContributionLimitsNote />
          </div>
        )}
      </details>

      <div className="report-actions">
        {writing ? (
          <button type="button" className="button" onClick={() => abort.current?.abort()}>
            Cancel
          </button>
        ) : (
          <button
            type="button"
            className="button primary"
            disabled={blocked || !providerKeys().anthropic}
            onClick={() => void write()}
          >
            {review
              ? 'Write a new review'
              : grouped
                ? 'Review them together'
                : 'Review my portfolio'}
          </button>
        )}
      </div>

      {!providerKeys().anthropic && !writing && <NoAnthropicKey what="a review" />}
      {error !== null && <ErrorNotice error={error} />}
      {latest.error !== null && <ErrorNotice error={latest.error} />}

      {writing ? (
        <div className="stack" style={{ gap: 10 }} aria-live="polite">
          <div className="filter-row" style={{ alignItems: 'center' }}>
            <div className="spinner" />
            <span>
              {progress.characters > 0
                ? `Writing the review (${progress.characters.toLocaleString()} characters)…`
                : webSearch
                  ? 'Measuring the portfolio, searching the web, and reasoning…'
                  : 'Measuring the portfolio and reasoning…'}
            </span>
          </div>
          <WaitingNote
            wait={effectiveWait(wait, waitPlans.data)}
            quiet={!progress.thinking && progress.characters === 0 && !progress.searches.length}
          />
          <AiProgressDetail progress={progress} />
        </div>
      ) : review ? (
        <>
          <ReportHeading
            label={opened !== null ? 'Saved review' : 'Latest review'}
            at={review.generated_at}
            onLatest={opened !== null ? () => setOpened(null) : undefined}
          />
          <Review response={review} />
        </>
      ) : latest.isLoading || earlier.isLoading ? (
        <div className="empty">
          <div className="spinner" style={{ margin: '0 auto' }} />
        </div>
      ) : opened !== null && earlier.error !== null ? (
        // Deleted elsewhere, as in another tab, since the list was shown.
        <div className="filter-row" style={{ alignItems: 'center' }}>
          <ErrorNotice error={earlier.error} />
          <button type="button" className="button" onClick={() => setOpened(null)}>
            Show the latest
          </button>
        </div>
      ) : (
        <div className="empty">
          {!hasHoldings
            ? 'Save holdings with prices to have them reviewed.'
            : stale
              ? 'Save your changes to review the new holdings.'
              : 'No review yet.'}
        </div>
      )}
      <SavedReviews
        openedId={opened}
        onOpen={setOpened}
        onDelete={(id) => void removeReview(id)}
        nameOf={nameOf}
      />
      <ExternalClaude
        getPrompt={getPrompt}
        onPaste={pasteAnswer}
        askEffort
        keepAs={exportKey}
        disabled={writing || blocked}
        webSearch={webSearch}
        beforePrompt={
          <ArticleWriterChoice
            value={articleWriter}
            onChange={chooseArticleWriter}
            hasKey={Boolean(providerKeys().anthropic)}
            topic="reviewOutsideArticles"
          />
        }
        promptStep={(_, finish) =>
          articleStep?.exported.outside_articles && (
            <OutsideArticles
              plan={articleStep.exported.outside_articles}
              initial={articleAnswers}
              keepAs="review"
              onBuild={(answers, effort) => buildWithArticles(answers, effort, finish)}
            />
          )
        }
        waitingForFirstStep={
          Boolean(candidates?.whole_screener) &&
          keptFirstPass === null &&
          firstPassEstimate.data?.needed !== false
        }
        firstStep={
          candidates?.whole_screener ? (
            <FirstPassOutside
              exportPrompts={() => exportReviewFirstPassPrompts(firstPassRequest())}
              importAnswers={(responses, effort) =>
                importReviewFirstPass({
                  request: firstPassRequest(),
                  responses,
                  effort_used: effort,
                })
              }
              made={keptFirstPass}
              onMade={keepFirstPass}
              disabled={writing || blocked}
            />
          ) : undefined
        }
      />
    </Card>
  )
}

/** One account's own cash and, when asked for, its own goals, in a review of several. */
function AccountFields({
  number,
  name,
  summary,
  draft,
  withGoals,
  onChange,
}: {
  number: number
  name: string
  summary: PortfolioSummary | undefined
  draft: AccountDraft
  withGoals: boolean
  onChange: (next: Partial<AccountDraft>) => void
}) {
  const id = `review-account-${number}`
  const type = summary?.account_type
  return (
    <fieldset className="review-account">
      <legend>
        {name}
        {type && <span className="muted"> · {accountTypeLabel(type)}</span>}
        {summary?.contribution_room != null && (
          <span className="muted"> · {money(summary.contribution_room, 'USD', 0)} room left</span>
        )}
      </legend>
      <div className="filter-row" style={{ alignItems: 'flex-end' }}>
        <div className="field" style={{ width: 230 }}>
          <span className="heading-with-info">
            Cash to invest, not in a holding or fund
            <InfoTip topic="accountCash" />
          </span>
          <span className="money-input">
            <span aria-hidden="true">$</span>
            <input
              type="number"
              min={0}
              step="any"
              aria-label={`Cash in ${name} to invest, not in a holding or fund, in dollars`}
              value={draft.cash}
              onChange={(e) => onChange({ cash: e.target.value })}
            />
          </span>
        </div>
        {withGoals && (
          <>
            <div className="field">
              <span className="heading-with-info">
                Risk tolerance
                <InfoTip topic="reviewRisk" />
              </span>
              <Segmented
                label={`Risk tolerance for ${name}`}
                value={draft.risk}
                options={RISKS}
                onChange={(risk) => onChange({ risk })}
              />
            </div>
            <div className="field">
              <label htmlFor={`${id}-horizon`}>Horizon</label>
              <div className="field-pair">
                <input
                  id={`${id}-horizon`}
                  type="number"
                  min={0}
                  max={draft.horizonUnit === 'years' ? 60 : 720}
                  style={{ width: 80 }}
                  aria-label={`Horizon for ${name}`}
                  value={draft.horizon}
                  onChange={(e) => onChange({ horizon: e.target.value })}
                />
                <select
                  aria-label={`Horizon unit for ${name}`}
                  value={draft.horizonUnit}
                  onChange={(e) => onChange({ horizonUnit: e.target.value as HorizonUnit })}
                >
                  <option value="months">months</option>
                  <option value="years">years</option>
                </select>
              </div>
            </div>
            <label className="field" style={{ flex: 1, minWidth: 200 }}>
              <span>Anything else about this account</span>
              <input
                type="text"
                maxLength={1000}
                aria-label={`Anything else about ${name}`}
                placeholder="e.g. for a house in five years"
                value={draft.notes}
                onChange={(e) => onChange({ notes: e.target.value })}
              />
            </label>
          </>
        )}
      </div>
    </fieldset>
  )
}

const DIVERSIFICATION_STEPS = ['poor', 'fair', 'good', 'strong'] as const
const DIVERSIFICATION_METER = {
  poor: 'critical',
  fair: 'warning',
  good: 'neutral',
  strong: 'good',
} as const

function Review({ response }: { response: PortfolioAnalysisResponse }) {
  const [view, setView] = useReportView()
  return (
    <ReportSources research={response.context.web_research}>
      <article className="report">
        <AskedFor
          items={reviewAskedFor(response.context, writtenOutside(response.model))}
          model={response.model}
          effort={response.effort}
          version={response.app_version}
        />
        <ReportViewToggle view={view} onChange={setView} />
        {view === 'text' ? (
          <TextReview response={response} />
        ) : (
          <VisualReview response={response} />
        )}
        {view === 'text' && <WebSources research={response.context.web_research} />}
        <p className="disclaimer" style={{ marginTop: 16 }}>
          {(response.context.accounts?.length ?? 0) > 1 &&
            `Covers ${listed(response.context.accounts!.map((a) => `${a.account} (${money(a.value, 'USD', 0)})`))} together${response.group_mode === 'separate' ? ', each with its own plan' : ', as one portfolio'} · `}
          {response.context.claude_picks &&
            `Given your Claude’s Picks of ${dateTime(response.context.claude_picks.generated_at)} for ${response.context.claude_picks.horizon} · `}
          Written by {modelName(response.model, response.effort)} ·{' '}
          {dateTime(response.generated_at)} · {historyLabel(response)} of price history
          {response.cached &&
            !writtenOutside(response.model) &&
            ' · a saved copy of the same request, not billed again'}{' '}
          · {response.disclaimer}
        </p>
      </article>
    </ReportSources>
  )
}

function VisualReview({ response }: { response: PortfolioAnalysisResponse }) {
  const { report, context } = response
  const stats = context.portfolio
  const tabs: Tab[] = [
    {
      id: 'overview',
      label: 'Overview',
      content: (
        <div className="stack" style={{ gap: 14 }}>
          <div className="stats">
            <Stat
              info="annualizedVolatility"
              label="Volatility"
              value={percent(stats.volatility)}
            />
            <Stat info="maxDrawdown" label="Max drawdown" value={percent(stats.max_drawdown)} />
            <Stat
              info="diversificationRatio"
              label="Diversification ratio"
              value={number(stats.diversification_ratio)}
            />
            <Stat
              info="effectiveHoldings"
              label="Effective holdings"
              value={number(stats.effective_holdings, 1)}
              detail={`of ${context.holdings.length} held`}
            />
          </div>
          <Summary text={report.summary} />
        </div>
      ),
    },
    {
      id: 'assessment',
      label: 'Strengths and risks',
      count: report.strengths.length + report.key_risks.length,
      content: (
        <div className="grid-2">
          <PointColumn title="Strengths" items={report.strengths} tone="good" />
          <div>
            <h3>
              Key risks <span className="report-tab-count">{report.key_risks.length}</span>
            </h3>
            <RiskCards risks={report.key_risks} />
          </div>
        </div>
      ),
    },
    {
      id: 'plan',
      label: (report.account_plans ?? []).length > 0 ? 'Plans' : 'Plan',
      count:
        (report.account_plans ?? []).length > 0
          ? (response.account_orders ?? []).reduce((n, o) => n + (o.plan?.trades.length ?? 0), 0)
          : response.plan?.trades.length,
      content: (
        <div className="stack" style={{ gap: 16 }}>
          <div className="plan-summary report-summary">
            {paragraphs(report.plan_summary).map((paragraph) => (
              <Paragraph key={paragraph} text={paragraph} />
            ))}
          </div>
          {(report.account_plans ?? []).length > 0 ? (
            <AccountPlans response={response} />
          ) : (
            <>
              <AllocationChart response={response} />
              {response.plan && <Orders plan={response.plan} pricedAt={response.generated_at} />}
            </>
          )}
        </div>
      ),
    },
    {
      id: 'tradeoffs',
      label: 'Trade-offs',
      count: report.considerations.length,
      content: (
        <div className="stack" style={{ gap: 14 }}>
          <PointColumn title="Weigh before acting" items={report.considerations} tone="warning" />
          <FinePrint title="What the data cannot show" items={report.data_limitations} />
        </div>
      ),
    },
  ]
  return (
    <>
      <Verdict headline={report.headline}>
        <LevelMeter
          label="Risk level"
          info="riskLevel"
          steps={SEVERITY_ORDER}
          value={report.risk_level}
          tone={SEVERITY_TONE[report.risk_level]}
        />
        <LevelMeter
          label="Diversification"
          info="diversification"
          steps={DIVERSIFICATION_STEPS}
          value={report.diversification}
          tone={DIVERSIFICATION_METER[report.diversification]}
        />
      </Verdict>
      <ReportTabs label="Parts of the review" tabs={tabs} />
    </>
  )
}

/** The whole review on one page, every rationale written out. */
function TextReview({ response }: { response: PortfolioAnalysisResponse }) {
  const { report, context } = response
  return (
    <>
      <div className="filter-row" style={{ alignItems: 'center', marginBottom: 8 }}>
        <span className={`badge ${badgeTone(SEVERITY_TONE[report.risk_level])}`}>
          Risk level: {report.risk_level}
          <InfoTip topic="riskLevel" />
        </span>
        <span className={`badge ${badgeTone(DIVERSIFICATION_METER[report.diversification])}`}>
          Diversification: {report.diversification}
          <InfoTip topic="diversification" />
        </span>
        <span className="badge">
          Volatility {percent(context.portfolio.volatility)}
          <InfoTip topic="annualizedVolatility" />
        </span>
        <span className="badge">
          Max drawdown {percent(context.portfolio.max_drawdown)}
          <InfoTip topic="maxDrawdown" />
        </span>
      </div>
      <p className="headline">{report.headline}</p>
      <FullText text={report.summary} />
      <div className="grid-2">
        <TextPoints title="Strengths" items={report.strengths} />
        <div>
          <h3>Key risks</h3>
          <TextRisks risks={report.key_risks} />
        </div>
      </div>
      <h3>Recommended plan</h3>
      <div className="report-summary">
        {paragraphs(report.plan_summary).map((paragraph) => (
          <Paragraph key={paragraph} text={paragraph} />
        ))}
      </div>
      {(report.account_plans ?? []).length > 0 ? (
        <AccountPlans response={response} text />
      ) : (
        <>
          <TargetTable response={response} />
          {response.plan && <Orders plan={response.plan} pricedAt={response.generated_at} />}
        </>
      )}
      <TextPoints title="Trade-offs and what would change the plan" items={report.considerations} />
      <TextPoints title="Data limitations" items={report.data_limitations} />
    </>
  )
}

/** One position of Claude's plan as shown: cash under the money-market fund it sits in,
 * or as Cash when there is none, never as the ticker CASH. */
interface PlanRow {
  symbol: string
  cash: boolean
  keep: boolean
  now: number
  target: number
  why: string
}

/** Each holding's weight within one account, from how many shares of it the account holds. */
function accountWeights(response: PortfolioAnalysisResponse, account: string): Map<string, number> {
  const values = response.context.holdings.map((h) => {
    const shares = h.accounts?.find((held) => held.account === account)?.shares ?? 0
    return [h.symbol, shares * (h.price ?? 0)] as const
  })
  const total = values.reduce((sum, [, value]) => sum + value, 0)
  return new Map(values.filter(([, v]) => v > 0).map(([symbol, v]) => [symbol, v / total]))
}

function planRows(response: PortfolioAnalysisResponse, plan?: AccountPlan): PlanRow[] {
  const holdings = new Map(response.context.holdings.map((h) => [h.symbol, h]))
  const positions = plan ? plan.target_allocation : response.report.target_allocation
  const weights = plan ? accountWeights(response, plan.account) : null
  const marked = positions.some((t: TargetPosition) => t.cash)
  return positions.map((target: TargetPosition) => {
    const symbol = target.symbol.trim().toUpperCase()
    const held = holdings.get(symbol)
    // Reviews written before cash was marked called it CASH.
    const cash = Boolean(target.cash || held?.cash) || (!marked && symbol === 'CASH' && !held)
    return {
      symbol: cash && !held ? 'Cash' : symbol,
      cash,
      keep: Boolean(target.keep),
      now: weights ? (weights.get(symbol) ?? 0) : (held?.weight ?? 0),
      target: target.target_weight,
      why: target.rationale,
    }
  })
}

/** A position's name: its ticker, the fund cash sits in with a Cash badge, or Cash. */
function PositionName({ row }: { row: PlanRow }) {
  if (!row.cash) return <>{row.symbol}</>
  return (
    <span className="heading-with-info" style={{ gap: 6 }}>
      {row.symbol === 'Cash' ? <span className="cash-position">Cash</span> : row.symbol}
      {row.symbol !== 'Cash' && <span className="badge">Cash</span>}
      <InfoTip topic="planCash" />
    </span>
  )
}

function TargetTable({
  response,
  plan,
}: {
  response: PortfolioAnalysisResponse
  plan?: AccountPlan
}) {
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Position</th>
            <th className="num">Now</th>
            <th className="num">
              Target
              <InfoTip topic="holdingWeight" />
            </th>
            <th>Why</th>
          </tr>
        </thead>
        <tbody>
          {planRows(response, plan).map((row) => (
            <tr key={row.symbol}>
              <td>
                <PositionName row={row} />
              </td>
              <td className="num">{percent(row.now)}</td>
              <td className="num">
                {percent(row.target)}
                {row.keep && <span className="muted"> · hold</span>}
              </td>
              <td className="wrap">{row.why}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Each position's weight now and Claude's target, biggest change first, with the
 * reason a click away. */
function AllocationChart({
  response,
  plan,
}: {
  response: PortfolioAnalysisResponse
  plan?: AccountPlan
}) {
  const rows = planRows(response, plan).sort(
    (a, b) => Math.abs(b.target - b.now) - Math.abs(a.target - a.now),
  )
  const scale = Math.max(0.01, ...rows.flatMap((row) => [row.now, row.target]))
  return (
    <div className="allocation">
      <div className="heading-with-info">
        <h3>Allocation: now and target</h3>
        <InfoTip topic="holdingWeight" />
      </div>
      <div className="allocation-legend" aria-hidden="true">
        <span className="swatch now" /> Now <span className="swatch target" /> Target
      </div>
      <ul>
        {rows.map((row) => {
          const change = row.target - row.now
          const held = row.keep || Math.abs(change) < 0.0005
          const label = held
            ? 'Hold'
            : `${change > 0 ? '▲ +' : '▼ −'}${(Math.abs(change) * 100).toFixed(1)} pts`
          return (
            <li key={row.symbol}>
              <details>
                <summary>
                  <span className="allocation-symbol">
                    <PositionName row={row} />
                  </span>
                  <span
                    className="allocation-bars"
                    role="img"
                    aria-label={`${row.symbol}: ${percent(row.now)} now, ${percent(row.target)} target`}
                  >
                    <span className="bar now" style={{ width: `${(row.now / scale) * 100}%` }} />
                    <span
                      className="bar target"
                      style={{ width: `${(row.target / scale) * 100}%` }}
                    />
                  </span>
                  <span className="allocation-weights">
                    {percent(row.now)} → {percent(row.target)}
                  </span>
                  <span className={`allocation-change${held ? ' muted' : ''}`}>{label}</span>
                </summary>
                <p>{row.why}</p>
              </details>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** Each account's own plan, in a review that gave every account one: what it is, how much
 * of the new cash goes into it, its targets, and its orders. */
function AccountPlans({
  response,
  text = false,
}: {
  response: PortfolioAnalysisResponse
  text?: boolean
}) {
  const accounts = new Map((response.context.accounts ?? []).map((a) => [a.account, a]))
  const orders = new Map((response.account_orders ?? []).map((o) => [o.account, o.plan]))
  return (
    <div className="stack" style={{ gap: 20 }}>
      {(response.report.account_plans ?? []).map((plan) => {
        const account = accounts.get(plan.account)
        const placed = orders.get(plan.account)
        return (
          <section key={plan.account} className="account-plan">
            <h3>
              {plan.account}
              {account?.account_type_name && (
                <span className="muted"> · {account.account_type_name}</span>
              )}
            </h3>
            <p className="headline">{plan.headline}</p>
            <div className="report-summary">
              {paragraphs(plan.plan_summary).map((paragraph) => (
                <Paragraph key={paragraph} text={paragraph} />
              ))}
            </div>
            {plan.new_cash > 0 && (
              <p>
                <span className="badge good">
                  Deposit {money(plan.new_cash, 'USD', 0)} of the new cash here
                </span>
              </p>
            )}
            {text ? (
              <TargetTable response={response} plan={plan} />
            ) : (
              <AllocationChart response={response} plan={plan} />
            )}
            {placed && <Orders plan={placed} pricedAt={response.generated_at} />}
          </section>
        )
      })}
    </div>
  )
}

const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? '' : 's'}`

function Orders({ plan, pricedAt }: { plan: RebalancePlan; pricedAt: string }) {
  const sells = plan.trades.filter((trade) => trade.action === 'sell')
  const buys = plan.trades.filter((trade) => trade.action === 'buy')
  const total = (trades: PlannedTrade[]) => trades.reduce((sum, t) => sum + t.value, 0)
  return (
    <div>
      <h3>Orders</h3>
      {plan.trades.length > 0 && (
        <div className="order-summary">
          <span className="badge warning">
            Sell {money(total(sells), 'USD', 0)} · {plural(sells.length, 'order')}
          </span>
          <span className="badge good">
            Buy {money(total(buys), 'USD', 0)} · {plural(buys.length, 'order')}
          </span>
          <span className="badge">
            Cash after{plan.cash_symbol ? ` (in ${plan.cash_symbol})` : ''}{' '}
            {money(plan.cash_after, 'USD', 0)}
          </span>
        </div>
      )}
      {plan.trades.length === 0 ? (
        <p>No trades: the portfolio is already at its targets.</p>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>
                  <span className="heading-with-info">
                    Order
                    <InfoTip topic="fractionalShares" />
                  </span>
                </th>
                <th>Symbol</th>
                <th className="num">Shares</th>
                <th className="num">Price</th>
                <th className="num">Amount (est.)</th>
                <th>Type</th>
              </tr>
            </thead>
            <tbody>
              {plan.trades.map((trade) => (
                <tr key={`${trade.action}-${trade.symbol}`}>
                  <td>
                    <span className="order-badges">
                      <span className={`badge ${trade.action === 'buy' ? 'good' : 'warning'}`}>
                        {trade.action === 'buy' ? 'Buy' : 'Sell'}
                      </span>
                      {trade.fractional && <span className="badge">Fractional</span>}
                    </span>
                  </td>
                  <td>{trade.symbol}</td>
                  <td className="num">{trade.shares == null ? '—' : shareCount(trade.shares)}</td>
                  <td className="num">{money(trade.price)}</td>
                  <td className="num">{money(trade.value)}</td>
                  <td>
                    {trade.order_type === 'limit'
                      ? `Limit at ${money(trade.limit_price)}${trade.fractional ? ', day order' : ''}`
                      : 'Market'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="disclaimer">
        Sized at prices as of {dateTime(pricedAt)} from {money(plan.total_value)}, including any new
        cash; {money(plan.cash_after)} would be left as cash
        {plan.cash_symbol ? `, in ${plan.cash_symbol}, which needs no order` : ''}. Prices move:
        check them, and place sells before buys.
      </p>
      {(plan.notes ?? []).length > 0 && (
        <div style={{ marginTop: 8 }}>
          <Notice tone="warning">
            {plan.notes!.length === 1 ? (
              plan.notes![0]
            ) : (
              <ul className="notice-list">
                {plan.notes!.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            )}
          </Notice>
        </div>
      )}
    </div>
  )
}
