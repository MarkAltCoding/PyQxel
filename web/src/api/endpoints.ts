// One function per API route the pages use.
import { api, ApiError, send } from './client'
import type {
  AutomaticChecksStatus,
  FollowStatus,
  CheckPromptExport,
  ClaudeCheckImport,
  ClaudeCheckRequest,
  PicksCheck,
  PicksChecks,
  Account,
  ApiKeyInfo,
  LinkedAccounts,
  PicksScheduleSettings,
  PicksScheduleStatus,
  BackgroundPicksRequest,
  BackgroundPicksStatus,
  PortfolioReviewList,
  ScheduleConflictCheck,
  ScheduleConflicts,
  AccountSettings,
  ContributionLimits,
  GroupMode,
  PortfolioSummary,
  AppSignInKey,
  LinkAddress,
  RenewedKey,
  LinkSent,
  PasswordSignedIn,
  RecoveryAsked,
  RecoveryCodes,
  RecoveryResult,
  TwoFactorSetup,
  TwoFactorSignedIn,
  TwoFactorStatus,
  PasswordSignInInfo,
  AutoTopUp,
  RefundRequestSent,
  BillingStatus,
  CheckoutLink,
  NightlyRefreshSettings,
  NightlyRefreshStatus,
  NightlySharing,
  NightlySharingCheck,
  RefreshTickerList,
  FirstPassEstimate,
  ArticleBatch,
  ArticleBatchCount,
  FirstPassImport,
  PicksArticlesImport,
  ReviewArticlesImport,
  ReviewFirstPassImport,
  FirstPassPromptExport,
  FirstPassResult,
  TickerCoverageList,
  PlannedFetch,
  UsageEstimate,
  UsageResponse,
  AnalysisImport,
  AnalysisPromptExport,
  AdminSettingsUpdate,
  AssistantRequest,
  AssistantResponse,
  AnalysisList,
  AnalysisRequest,
  AnalysisResponse,
  BacktestList,
  BacktestRequest,
  BacktestResponse,
  CompanyMetrics,
  PeerTable,
  CopulaFitResponse,
  CrossSectionalBacktestRequest,
  CrossSectionalBacktestResponse,
  CustomBacktestRequest,
  MultiAssetCustomBacktestRequest,
  AiLimits,
  AlternativeData,
  MarketCalendar,
  MarketNews,
  MarketNewsCategory,
  FactorRegression,
  HoldingShares,
  HoldingsResponse,
  GainWindow,
  HoldingChangesResponse,
  HoldingRangesResponse,
  PortfolioList,
  MarketSignals,
  NewsResponse,
  PicksImport,
  PicksBenchmark,
  PicksScope,
  PicksList,
  PicksPerformance,
  PicksRecord,
  PicksTwinPerformance,
  PicksScorecard,
  SavedPicksList,
  PicksPromptExport,
  PicksCandidateList,
  FeatureUsage,
  PicksRequest,
  PicksResponse,
  SavedState,
  PortfolioAnalysisRequest,
  WaitPlans,
  PortfolioAnalysisResponse,
  PortfolioPromptExport,
  PortfolioReviewImport,
  PromptExport,
  PriceHistory,
  ScreenRequest,
  ScreenResponse,
  SearchResponse,
  SignInProvider,
  SimulationRequest,
  SimulationList,
  SimulationResponse,
  TickerInfo,
  FundProfile,
  UniverseStatus,
  VolatilityEstimate,
} from './types'

const V1 = '/api/v1'
const path = (symbol: string) => `${V1}/stocks/${encodeURIComponent(symbol)}`

export const getAccount = (key?: string) => api<Account>(`${V1}/me`, { key })
export const getSignInProviders = () => api<SignInProvider[]>(`${V1}/auth/providers`)
/** Trades the one-time code a sign-in handed the native app, and its verifier, for a key. */
export const collectAppSignIn = (code: string, verifier: string) =>
  api<AppSignInKey>(`${V1}/auth/app/collect`, { method: 'POST', body: { code, verifier } })
/** Whether this server offers signing in with an email and password. */
export const getPasswordSignIn = () => api<PasswordSignInInfo>(`${V1}/auth/password`)
/** Emails `email` a link to choose a password, which makes the account if it has none. */
export const sendPasswordLink = (email: string) =>
  api<LinkSent>(`${V1}/auth/password/link`, { method: 'POST', body: { email } })
/** The address an emailed link was sent to, without using the link up. */
export const checkPasswordLink = (token: string) =>
  api<LinkAddress>(`${V1}/auth/password/check`, { method: 'POST', body: { token } })
/** Sets the password an emailed link was sent for, and signs in; `signOutEverywhere` also
 * revokes every other key to the account, those made for scripts included. */
export const setPassword = (token: string, password: string, signOutEverywhere: boolean) =>
  api<PasswordSignedIn>(`${V1}/auth/password/set`, {
    method: 'POST',
    body: { token, password, sign_out_everywhere: signOutEverywhere },
  })
/** Signs in with an email and password; `app` names the native app's key as its own. */
export const signInWithPassword = (email: string, password: string, app: boolean) =>
  api<PasswordSignedIn>(`${V1}/auth/password/sign-in`, {
    method: 'POST',
    // `two_factor` says this app can ask for a code; released apps before it cannot.
    body: { email, password, app, two_factor: true },
  })
/** Finishes a sign-in that needs a two-factor code, with the token its first step gave. */
export const finishTwoFactorSignIn = (token: string, code: string) =>
  api<TwoFactorSignedIn>(`${V1}/auth/two-factor`, { method: 'POST', body: { token, code } })
/** Whether the account asks for a two-factor code, and how many recovery codes are left. */
export const getTwoFactor = () => api<TwoFactorStatus>(`${V1}/me/two-factor`)
/** A new authenticator secret to scan; nothing changes until a code from it confirms it. */
export const startTwoFactor = () =>
  api<TwoFactorSetup>(`${V1}/me/two-factor/setup`, { method: 'POST' })
/** Turns two-factor sign-in on with a code from the new secret; returns recovery codes. */
export const enableTwoFactor = (code: string, signOutOtherDevices: boolean) =>
  api<RecoveryCodes>(`${V1}/me/two-factor/enable`, {
    method: 'POST',
    body: { code, sign_out_other_devices: signOutOtherDevices },
  })
/** New recovery codes in place of the old ones, with a current code. */
export const replaceRecoveryCodes = (code: string) =>
  api<RecoveryCodes>(`${V1}/me/two-factor/recovery-codes`, { method: 'POST', body: { code } })
/** Emails a link that turns two-factor sign-in off a day later, for a lost phone and codes;
 * `token` is the waiting sign-in's, which proves its first step passed. */
export const askTwoFactorRecovery = (token: string) =>
  api<RecoveryAsked>(`${V1}/auth/two-factor/recovery`, { method: 'POST', body: { token } })
/** Turns two-factor sign-in off with the emailed recovery link, once its day has passed. */
export const finishTwoFactorRecovery = (token: string) =>
  api<RecoveryResult>(`${V1}/auth/two-factor/recovery/finish`, { method: 'POST', body: { token } })
/** Cancels a recovery by email with the cancel link from its email. */
export const cancelTwoFactorRecoveryByLink = (token: string) =>
  api<RecoveryResult>(`${V1}/auth/two-factor/recovery/cancel`, { method: 'POST', body: { token } })
/** Cancels the account's recovery by email in progress, from a signed-in device, with a
 * current code or a recovery code. */
export const cancelTwoFactorRecovery = (code: string) =>
  api<TwoFactorStatus>(`${V1}/me/two-factor/recovery/cancel`, { method: 'POST', body: { code } })
/** Turns two-factor sign-in off, with a current code or a recovery code. */
export const disableTwoFactor = (code: string) =>
  api<TwoFactorStatus>(`${V1}/me/two-factor/disable`, { method: 'POST', body: { code } })
/** A new sign-in key in place of `key` once it is a day old, or `null` when not due. */
export const renewSignIn = (key: string) =>
  api<RenewedKey>(`${V1}/auth/renew`, { method: 'POST', key })
/** Revokes `key` if signing in issued it; keys made for scripts keep working. */
export const revokeSignIn = (key: string) =>
  api<void>(`${V1}/auth/signout`, { method: 'POST', key })
export const updateLimits = (body: AiLimits) =>
  api<Account>(`${V1}/me/limits`, { method: 'PUT', body })
export const updateAdminSettings = (body: AdminSettingsUpdate) =>
  api<Account>(`${V1}/me/admin`, { method: 'PUT', body })
export const deleteAccount = () => api<void>(`${V1}/me`, { method: 'DELETE' })
export const getApiKeys = () => api<ApiKeyInfo[]>(`${V1}/me/api-keys`)
export const revokeApiKey = (id: string) =>
  api<void>(`${V1}/me/api-keys/${encodeURIComponent(id)}`, { method: 'DELETE' })
/** The GitHub and Google accounts that sign in to this one, removed ones too. */
export const getLinkedAccounts = () => api<LinkedAccounts>(`${V1}/me/linked-accounts`)
/** Stops a linked account from signing in, or allows it again; `code` is for two-factor. */
export const changeLinkedAccount = (id: string, change: 'remove' | 'allow', code: string | null) =>
  api<LinkedAccounts>(`${V1}/me/linked-accounts/${encodeURIComponent(id)}/${change}`, {
    method: 'POST',
    body: { code },
  })
export const getBilling = () => api<BillingStatus>(`${V1}/me/billing`)

export const buyCredit = (amountCents: number, saveCard = false) =>
  api<CheckoutLink>(`${V1}/me/billing/top-up`, {
    method: 'POST',
    body: { amount_cents: amountCents, save_card: saveCard },
  })

export const setAutoTopUp = (enabled: boolean, belowCents: number, amountCents: number) =>
  api<AutoTopUp>(`${V1}/me/billing/auto-top-up`, {
    method: 'PUT',
    body: { enabled, below_cents: belowCents, amount_cents: amountCents },
  })

export const forgetCard = () => api<void>(`${V1}/me/billing/card`, { method: 'DELETE' })

export const requestRefund = () =>
  api<RefundRequestSent>(`${V1}/me/billing/refund-request`, { method: 'POST' })

export const openBillingPortal = () =>
  api<CheckoutLink>(`${V1}/me/billing/portal`, { method: 'POST' })

export const getNightlyRefresh = () => api<NightlyRefreshStatus>(`${V1}/me/nightly-refresh`)
/** The status, with `key_use` saying what a refresh on `keys`, with each price-history key
 * fetching up to its limit in `limits` (KEY:COUNT or KEY:all), would send on each key. */
export const previewNightlyRefresh = (
  keys: string[],
  limits: string[],
  universes: string[],
  customSymbols: string[],
) =>
  api<NightlyRefreshStatus>(`${V1}/me/nightly-refresh`, {
    query: {
      use_key: keys,
      price_limit: limits,
      universe: universes,
      custom_symbol: customSymbols,
    },
  })

/** Each key's plan usage; `plans` are `provider:plan` choices for keys not on a free plan. */
export const getUsage = (plans: string[]) =>
  api<UsageResponse>(`${V1}/usage`, { query: { plan: plans } })
/** About how many requests fetching `fetches` would send on each key. Fetches nothing. */
export const estimateUsage = (fetches: PlannedFetch[], plans: Record<string, string>) =>
  api<UsageEstimate>(`${V1}/usage/estimate`, { method: 'POST', body: { fetches, plans } })
/** Deletes every price history PyQxel keeps for the user. */
export const deleteStoredPrices = () =>
  send(`${V1}/usage/stored-prices`, { method: 'DELETE' }).then(() => undefined)
/** Opts in, or changes the time; the keys this request carries are stored, encrypted. */
export const enableNightlyRefresh = (body: NightlyRefreshSettings) =>
  api<NightlyRefreshStatus>(`${V1}/me/nightly-refresh`, { method: 'PUT', body })
/** Every ticker the refresh's settings cover, and which the stored screener holds; built
 * from stored data, so it asks no provider. */
export const getRefreshTickers = () => api<RefreshTickerList>(`${V1}/me/nightly-refresh/tickers`)
/** Whether the refresh fetches each of `symbols`, and whether adding it would. */
export const checkRefreshCoverage = (symbols: string[]) =>
  api<TickerCoverageList>(`${V1}/me/nightly-refresh/coverage`, {
    method: 'POST',
    body: { symbols },
  })
/** How many other users' refreshes would start with each run of a schedule being
 * considered, over the next two weeks, each counted on the days it runs. */
export const checkRefreshSharing = (body: NightlySharingCheck) =>
  api<NightlySharing>(`${V1}/me/nightly-refresh/sharing`, { method: 'POST', body })
/** Adds `symbols` to the tickers the refresh fetches, keeping every other setting. */
export const addRefreshSymbols = (symbols: string[]) =>
  api<NightlyRefreshStatus>(`${V1}/me/nightly-refresh/custom-symbols`, {
    method: 'POST',
    body: { symbols },
  })
/** Opts out; the stored keys are deleted at once. */
export const disableNightlyRefresh = () =>
  api<NightlyRefreshStatus>(`${V1}/me/nightly-refresh`, { method: 'DELETE' })

export const search = (q: string, signal?: AbortSignal) =>
  api<SearchResponse>(`${V1}/search`, { query: { q, limit: 8 }, signal })

export const getTicker = (symbol: string) => api<TickerInfo>(path(symbol))
export const getFund = (symbol: string) => api<FundProfile>(`${path(symbol)}/fund`)
export const getHistory = (symbol: string, period: string, interval: string) =>
  api<PriceHistory>(`${path(symbol)}/history`, { query: { period, interval } })
export const getVolatility = (symbol: string, period: string, model: 'garch' | 'ewma') =>
  api<VolatilityEstimate>(`${path(symbol)}/volatility`, { query: { period, model, horizon: 21 } })
export const getFactors = (symbol: string, period: string, model: string) =>
  api<FactorRegression>(`${path(symbol)}/factors`, { query: { period, model } })
export const getAlternative = (symbol: string) =>
  api<AlternativeData>(`${path(symbol)}/alternative`)
/** The smallest company whose earnings the calendar lists when a ceiling is chosen, so
 * "less than" does not list thousands of tiny companies. */
export const CALENDAR_FLOOR = 1e9

/** The calendar of the next `days` days, with the earnings of companies worth at least
 * `marketCap`, or, when `below`, worth from `CALENDAR_FLOOR` up to less than it. */
export const getMarketCalendar = (days: number, marketCap: number, below = false) =>
  api<MarketCalendar>(`${V1}/markets/calendar`, {
    query: below
      ? { days, min_market_cap: CALENDAR_FLOOR, max_market_cap: marketCap }
      : { days, min_market_cap: marketCap },
  })
export const getMarketNews = (category: MarketNewsCategory) =>
  api<MarketNews>(`${V1}/markets/news`, { query: { category } })
export const getMetrics = (symbol: string) => api<CompanyMetrics>(`${path(symbol)}/metrics`)

export const getPeers = (symbol: string) => api<PeerTable>(`${path(symbol)}/peers`)
export const getSignals = (symbol: string) => api<MarketSignals>(`${path(symbol)}/signals`)
export const getNews = (symbol: string) =>
  api<NewsResponse>(`${path(symbol)}/news`, { query: { limit: 200 } })

export const listAnalyses = (symbol: string) =>
  api<AnalysisList>(`${V1}/analyses`, { query: { symbol, limit: 10 } })
export const getAnalysis = (id: string) => api<AnalysisResponse>(`${V1}/analyses/${id}`)
/** Stored reports, newest first: one stock's, or every stock's when `symbol` is null. */
export const listSavedReports = (symbol: string | null) =>
  api<AnalysisList>(`${V1}/analyses`, { query: { symbol, limit: 200 } })
export const deleteAnalysis = (id: string) =>
  api<void>(`${V1}/analyses/${encodeURIComponent(id)}`, { method: 'DELETE' })
export const streamAnalysis = (symbol: string, body: AnalysisRequest, signal: AbortSignal) =>
  send(`${path(symbol)}/analysis/stream`, { method: 'POST', body, signal })
// Claude outside the app: the prompt to paste there, and the answer brought back.
export const exportAnalysisPrompt = (symbol: string, body: AnalysisRequest) =>
  api<AnalysisPromptExport>(`${path(symbol)}/analysis/prompt`, { method: 'POST', body })
export const importAnalysis = (symbol: string, body: AnalysisImport) =>
  api<AnalysisResponse>(`${path(symbol)}/analysis/import`, { method: 'POST', body })

export const runBacktest = (symbol: string, body: BacktestRequest) =>
  api<BacktestResponse>(`${path(symbol)}/backtest`, { method: 'POST', body })
/** Scores positions a custom strategy computed in the browser; the server never runs its code. */
export const runCustomBacktest = (symbol: string, body: CustomBacktestRequest) =>
  api<BacktestResponse>(`${path(symbol)}/backtest/custom`, { method: 'POST', body })
/** Ranks a universe of stocks against one another; the result is not stored. */
export const runCrossSectionalBacktest = (body: CrossSectionalBacktestRequest) =>
  api<CrossSectionalBacktestResponse>(`${V1}/backtests/cross-sectional`, { method: 'POST', body })
/** Scores weights a custom strategy set across several symbols in the browser. */
export const runMultiAssetCustomBacktest = (body: MultiAssetCustomBacktestRequest) =>
  api<BacktestResponse>(`${V1}/backtests/custom`, { method: 'POST', body })
export const listBacktests = () => api<BacktestList>(`${V1}/backtests`, { query: { limit: 50 } })
export const getBacktest = (id: string) => api<BacktestResponse>(`${V1}/backtests/${id}`)
export const deleteBacktest = (id: string) =>
  api<void>(`${V1}/backtests/${id}`, { method: 'DELETE' })

/** A list's checks and its automatic-check setting. */
export const getPicksChecks = (id: string) => api<PicksChecks>(`${V1}/picks/${id}/checks`)
/** Turns a list's automatic checks on or off; `storeKeys` consents to storing the market
 * data keys this browser sends, when none are stored for no-browser work. */
export const setAutomaticChecks = (id: string, enabled: boolean, storeKeys = false) =>
  api<PicksChecks>(`${V1}/picks/${id}/checks/automatic`, {
    method: 'PUT',
    body: { enabled, store_keys: storeKeys },
  })
/** Every portfolio that keeps in step with a list of picks. */
export const getFollows = () => api<FollowStatus>(`${V1}/picks/follow`)
/** Brings followed portfolios up to the latest closes, at most once a trading day. */
export const syncFollows = () => api<FollowStatus>(`${V1}/picks/follow/sync`, { method: 'POST' })
/** Starts or stops keeping a list's rebuilt portfolios in step with it. */
export const setFollow = (id: string, on: boolean) =>
  api<FollowStatus>(`${V1}/picks/${id}/follow`, { method: 'PUT', body: { on } })
/** Dismisses a check's notice on its list. */
export const dismissCheck = (id: string, checkId: string) =>
  api<void>(`${V1}/picks/${id}/checks/${checkId}/seen`, { method: 'POST' })
/** Deletes a check, with every Claude check made after it; returns the checks left. */
export const deleteCheck = (id: string, checkId: string) =>
  api<PicksChecks>(`${V1}/picks/${id}/checks/${checkId}`, { method: 'DELETE' })
/** The keys automatic checks run on, and how many lists have them on. */
/** Streams a Claude check of a list: keep, trim, or sell each holding still held. */
export const streamClaudeCheck = (id: string, signal: AbortSignal, body: ClaudeCheckRequest = {}) =>
  send(`${V1}/picks/${id}/checks/claude/stream`, { method: 'POST', body, signal })
/** The prompt a Claude check would send, to run it outside the app. */
export const exportCheckPrompt = (id: string, body: ClaudeCheckRequest = {}) =>
  api<CheckPromptExport>(`${V1}/picks/${id}/checks/claude/prompt`, { method: 'POST', body })
/** Saves a check Claude wrote outside the app, from the exported prompt's context. */
export const importClaudeCheck = (id: string, body: ClaudeCheckImport) =>
  api<PicksCheck>(`${V1}/picks/${id}/checks/claude/import`, { method: 'POST', body })
export const getCheckKeys = () => api<AutomaticChecksStatus>(`${V1}/picks/checks/keys`)
export const getPortfolios = () => api<PortfolioList>(`${V1}/portfolio/portfolios`)
export const getHoldings = (portfolio: number) =>
  api<HoldingsResponse>(`${V1}/portfolio/holdings`, { query: { portfolio } })
/** The saved symbols and shares alone, without pricing them, which asks no provider. */
export const getSavedHoldings = (portfolio: number) =>
  api<HoldingsResponse>(`${V1}/portfolio/holdings`, { query: { portfolio, priced: false } })
/** Each holding's gain or loss over a preset window, or since a custom first day. */
export const getHoldingChanges = (symbols: string[], window: GainWindow | { since: string }) =>
  api<HoldingChangesResponse>(`${V1}/portfolio/changes`, {
    query: {
      symbols: symbols.join(','),
      ...(typeof window === 'string' ? { window } : { since: window.since }),
    },
  })
/** Each holding's lowest and highest price over the last 52 weeks. */
export const getHoldingRanges = (symbols: string[]) =>
  api<HoldingRangesResponse>(`${V1}/portfolio/ranges`, {
    query: { symbols: symbols.join(',') },
  })
/** The latest stored review of a portfolio, or of several together when `group` names
 * them and how they were reviewed, or null when there is none yet. */
export const getPortfolioReview = async (
  portfolio: number,
  group?: { portfolios: number[]; mode: GroupMode },
): Promise<PortfolioAnalysisResponse | null> => {
  try {
    return await api<PortfolioAnalysisResponse>(`${V1}/portfolio/analysis`, {
      query: group ? { portfolios: group.portfolios.map(String), mode: group.mode } : { portfolio },
    })
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
}
/** Says what kind of account a portfolio is, and how much more may go into it. */
export const saveAccountSettings = (portfolio: number, body: AccountSettings) =>
  api<PortfolioSummary>(`${V1}/portfolio/account`, { method: 'PUT', query: { portfolio }, body })
/** The IRS's yearly contribution limits for this tax year, and the next once published. */
export const getContributionLimits = () =>
  api<ContributionLimits>(`${V1}/portfolio/contribution-limits`)
export const streamPortfolioReview = (body: PortfolioAnalysisRequest, signal: AbortSignal) =>
  send(`${V1}/portfolio/analysis/stream`, { method: 'POST', body, signal })
export const exportPortfolioPrompt = (body: PortfolioAnalysisRequest) =>
  api<PortfolioPromptExport>(`${V1}/portfolio/analysis/prompt`, { method: 'POST', body })
export const importPortfolioReview = (body: PortfolioReviewImport) =>
  api<PortfolioAnalysisResponse>(`${V1}/portfolio/analysis/import`, { method: 'POST', body })
export const exportAssistantPrompt = (body: AssistantRequest) =>
  api<PromptExport>(`${V1}/backtests/assistant/prompt`, { method: 'POST', body })
export const importAssistantReply = (response: string) =>
  api<AssistantResponse>(`${V1}/backtests/assistant/import`, {
    method: 'POST',
    body: { response },
  })
/** Asks the strategy coding assistant; the conversation is sent each time, never stored. */
export const streamAssistant = (body: AssistantRequest, signal: AbortSignal) =>
  send(`${V1}/backtests/assistant/stream`, { method: 'POST', body, signal })
export const saveHoldings = (portfolio: number, holdings: HoldingShares[], name?: string) =>
  api<HoldingsResponse>(`${V1}/portfolio/holdings`, {
    method: 'PUT',
    query: { portfolio },
    body: { holdings, name: name ?? null },
  })
export const simulate = (body: SimulationRequest) =>
  api<SimulationResponse>(`${V1}/portfolio/simulate`, { method: 'POST', body })
export const listSimulations = () =>
  api<SimulationList>(`${V1}/portfolio/simulations`, { query: { limit: 200 } })
export const getSimulation = (id: string) =>
  api<SimulationResponse>(`${V1}/portfolio/simulations/${encodeURIComponent(id)}`)
export const deleteSimulation = (id: string) =>
  api<void>(`${V1}/portfolio/simulations/${encodeURIComponent(id)}`, { method: 'DELETE' })
export const fitCopula = (symbols: string[], period: string, maxHistoryCut: number | null) =>
  api<CopulaFitResponse>(`${V1}/portfolio/copula`, {
    method: 'POST',
    body: { symbols, period, max_history_cut: maxHistoryCut },
  })

export const screen = (body: ScreenRequest) =>
  api<ScreenResponse>(`${V1}/screener`, { method: 'POST', body })
export const getUniverseStatus = () => api<UniverseStatus>(`${V1}/screener/status`)

/** The account's newest Claude's Picks, or null when it has none yet. */
export const getLatestPicks = async (): Promise<PicksResponse | null> => {
  try {
    return await api<PicksResponse>(`${V1}/picks/latest`)
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
}
/** The account's stored lists of picks, newest first, without their reasons. */
/** Claude's Picks made on a schedule: what is set, when each runs next, and the last run. */
export const getPicksSchedule = () => api<PicksScheduleStatus>(`${V1}/me/picks-schedule`)
export const savePicksSchedule = (body: PicksScheduleSettings) =>
  api<PicksScheduleStatus>(`${V1}/me/picks-schedule`, { method: 'PUT', body })
export const deletePicksSchedule = () =>
  api<PicksScheduleStatus>(`${V1}/me/picks-schedule`, { method: 'DELETE' })
/** A list of picks made in the background, by the nightly job, so it may wait as long as
 * gathering all the data takes: where the latest stands, asking for one, and canceling one
 * that has not started. */
export const getBackgroundPicks = () => api<BackgroundPicksStatus>(`${V1}/picks/background`)
export const startBackgroundPicks = (body: BackgroundPicksRequest) =>
  api<BackgroundPicksStatus>(`${V1}/picks/background`, { method: 'POST', body })
/** What the latest background run was asked for, so any device can say what its prompt holds. */
export const getBackgroundRequest = () => api<PicksRequest>(`${V1}/picks/background/request`)
/** The prompt a background run made for Claude outside the app, once it is ready. */
export const getBackgroundPrompt = () => api<PicksPromptExport>(`${V1}/picks/background/prompt`)
export const cancelBackgroundPicks = () =>
  api<BackgroundPicksStatus>(`${V1}/picks/background`, { method: 'DELETE' })
/** Where scheduled picks would start during the screener refresh, before either is saved. */
export const checkScheduleConflicts = (body: ScheduleConflictCheck) =>
  api<ScheduleConflicts>(`${V1}/me/schedule-conflicts`, { method: 'POST', body })
/** The stored portfolio reviews, newest first, each with what it was tailored to. */
export const listPortfolioReviews = () =>
  api<PortfolioReviewList>(`${V1}/portfolio/analyses`, { query: { limit: 30 } })
export const getStoredPortfolioReview = (id: string) =>
  api<PortfolioAnalysisResponse>(`${V1}/portfolio/analyses/${id}`)
export const deletePortfolioReview = (id: string) =>
  api<void>(`${V1}/portfolio/analyses/${id}`, { method: 'DELETE' })
export const listPicks = () => api<PicksList>(`${V1}/picks`, { query: { limit: 20 } })
export const getPicks = (id: string) => api<PicksResponse>(`${V1}/picks/${id}`)
/** The stored lists of picks, newest first, each with how it has done against ``benchmark``. */
export const getSavedPicks = (
  benchmark: PicksBenchmark,
  scope: PicksScope = 'portfolio',
  others: string[] = [],
  includeChecks = false,
) =>
  api<SavedPicksList>(`${V1}/picks/performance`, {
    query: {
      benchmark,
      scope,
      other_scope: others,
      ...(includeChecks ? { include_checks: 'true' } : {}),
    },
  })
/** How one stored list of picks has done, pick by pick and day by day. */
export const getPicksPerformance = (
  id: string,
  benchmark: PicksBenchmark,
  scope: PicksScope = 'portfolio',
  throughNextOpen = false,
  includeChecks = false,
) =>
  api<PicksPerformance>(`${V1}/picks/${id}/performance`, {
    // Sent only when asked, so the usual request stays as older servers know it.
    query: {
      benchmark,
      scope,
      ...(throughNextOpen ? { through_next_open: 'true' } : {}),
      ...(includeChecks ? { include_checks: 'true' } : {}),
    },
  })
/** PyQxel's scorecard of the routine a stored list belongs to, for its handoff. */
export const getPicksScorecard = (id: string) => api<PicksScorecard>(`${V1}/picks/${id}/scorecard`)
/** A stored list's score-only twin, measured beside it. */
export const getPicksTwin = (
  id: string,
  benchmark: PicksBenchmark,
  scope: PicksScope = 'portfolio',
) => api<PicksTwinPerformance>(`${V1}/picks/${id}/twin`, { query: { benchmark, scope } })
/** Several stored lists of picks measured together as one record. */
export const getPicksRecord = (
  ids: string[],
  benchmark: PicksBenchmark,
  scope: PicksScope = 'portfolio',
  others: string[] = [],
  includeChecks = false,
) =>
  api<PicksRecord>(`${V1}/picks/record`, {
    method: 'POST',
    body: {
      ids,
      benchmark,
      scope,
      other_scope: others.filter((id) => ids.includes(id)),
      ...(includeChecks ? { include_checks: true } : {}),
    },
  })
/** Every stored list of one holding period measured as one record, over years: those
 * made as part of a routine with `recurringOnly`. */
export const getTrackRecord = (
  benchmark: PicksBenchmark,
  scope: PicksScope = 'portfolio',
  includeChecks = false,
  horizonWeeks: number | null = null,
  recurringOnly = false,
) =>
  api<PicksRecord>(`${V1}/picks/track-record`, {
    query: {
      benchmark,
      scope,
      ...(includeChecks ? { include_checks: 'true' } : {}),
      ...(horizonWeeks != null ? { horizon_weeks: String(horizonWeeks) } : {}),
      ...(recurringOnly ? { recurring_only: 'true' } : {}),
    },
  })
export const deletePicks = (id: string) => api<void>(`${V1}/picks/${id}`, { method: 'DELETE' })
export const streamPicks = (body: PicksRequest, signal: AbortSignal) =>
  send(`${V1}/picks/stream`, { method: 'POST', body, signal })
/** Today's requests on each key by each part of the app, against the daily limits set. */
export const getFeatureUsage = () => api<FeatureUsage>(`${V1}/usage/features`)
/** The securities the next picks would weigh, from the stored screener alone. */
export const getPicksCandidates = (body: PicksRequest) =>
  api<PicksCandidateList>(`${V1}/picks/candidates`, { method: 'POST', body })
export const exportPicksPrompt = (body: PicksRequest) =>
  api<PicksPromptExport>(`${V1}/picks/prompt`, { method: 'POST', body })
/** What each wait would gather for a list of picks, by group; fetches nothing. */
export const getPicksWaitPlans = (body: PicksRequest) =>
  api<WaitPlans>(`${V1}/picks/wait-plans`, { method: 'POST', body })
/** What each wait would gather for a portfolio review, by group; fetches nothing. */
export const getReviewWaitPlans = (body: PortfolioAnalysisRequest) =>
  api<WaitPlans>(`${V1}/portfolio/analysis/wait-plans`, { method: 'POST', body })
/** What each wait would gather for a stock report; fetches nothing. */
export const getAnalysisWaitPlans = (symbol: string) =>
  api<WaitPlans>(`${path(symbol)}/analysis/wait-plans`)
export const importPicks = (body: PicksImport) =>
  api<PicksResponse>(`${V1}/picks/import`, { method: 'POST', body })
/** What weighing the whole screener would read and cost; from stored data, costs nothing. */
export const estimateFirstPass = (body: PicksRequest) =>
  api<FirstPassEstimate>(`${V1}/picks/first-pass/estimate`, { method: 'POST', body })
/** The whole screener's first-pass prompts, one per part, for Claude outside the app. */
export const exportFirstPassPrompts = (body: PicksRequest) =>
  api<FirstPassPromptExport>(`${V1}/picks/first-pass/prompt`, { method: 'POST', body })
/** The shortlist the pasted first-pass answers make; nothing is stored. */
export const importFirstPass = (body: FirstPassImport) =>
  api<FirstPassResult>(`${V1}/picks/first-pass/import`, { method: 'POST', body })
/** What Claude's pasted answer to one article batch gave; nothing is stored. */
export const checkArticleBatch = (groups: ArticleBatch['groups'], response: string) =>
  api<ArticleBatchCount>(`${V1}/picks/articles/check`, {
    method: 'POST',
    body: { groups, response },
  })
/** The picks prompt completed with the articles Claude wrote up outside the app. */
export const importArticleWriteUps = (body: PicksArticlesImport) =>
  api<PicksPromptExport>(`${V1}/picks/articles/import`, { method: 'POST', body })
/** The review prompt completed with the articles Claude wrote up outside the app. */
export const importReviewArticleWriteUps = (body: ReviewArticlesImport) =>
  api<PortfolioPromptExport>(`${V1}/portfolio/analysis/articles/import`, {
    method: 'POST',
    body,
  })
/** What weighing the whole screener would read and cost for a review's candidates. */
export const estimateReviewFirstPass = (body: PortfolioAnalysisRequest) =>
  api<FirstPassEstimate>(`${V1}/portfolio/analysis/first-pass/estimate`, { method: 'POST', body })
/** A review's first-pass prompts over the whole screener, for Claude outside the app. */
export const exportReviewFirstPassPrompts = (body: PortfolioAnalysisRequest) =>
  api<FirstPassPromptExport>(`${V1}/portfolio/analysis/first-pass/prompt`, {
    method: 'POST',
    body,
  })
/** The shortlist a review's pasted first-pass answers make; nothing is stored. */
export const importReviewFirstPass = (body: ReviewFirstPassImport) =>
  api<FirstPassResult>(`${V1}/portfolio/analysis/first-pass/import`, { method: 'POST', body })

/** Everything the app has saved to the account: drafts, screens, answers, and choices. */
export const getSavedState = () => api<SavedState>(`${V1}/me/saved`)
/** Saves each named value to the account, and forgets those given as null. */
export const putSavedState = (items: Record<string, string | null>, keepalive = false) =>
  api<SavedState>(`${V1}/me/saved`, { method: 'PUT', body: { items }, keepalive })
