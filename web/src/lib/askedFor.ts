// What a saved report was asked for, in words: the settings and notes the person gave, so a
// list of picks or a review opened again says what it was tailored to.

import type { PicksContext, PortfolioContext } from '../api/types'
import { listed, money } from './format'

const years = (value: number) =>
  value >= 1
    ? `${Number(value.toFixed(1))} ${value === 1 ? 'year' : 'years'}`
    : `${Math.round(value * 12)} months`

/** Whether Claude searched the web: `web_research` is the app's own search, so for a report
 * written outside the app its absence says nothing of what Claude read there. */
function searched(research: unknown, outside: boolean): string[] {
  if (research) return ['searched the web']
  return [outside ? 'written outside the app' : 'without a web search']
}

/** The settings of a list of picks, written `outside` the app or in it. */
export function picksAskedFor(context: PicksContext, outside = false): string[] {
  // Older saved reports may lack parts of what was asked; show what there is.
  const profile: Partial<PicksContext['profile']> = context.profile ?? {}
  const kinds = profile.asset_types?.length
    ? listed(profile.asset_types.map((kind) => (kind === 'etf' ? 'ETFs' : 'stocks')))
    : 'stocks and ETFs'
  // A candidate no measure and no first pass brought up is one the person added.
  const added = (context.candidates ?? [])
    .filter((c) => !c.lenses?.length && c.first_pass_rank == null)
    .map((c) => c.symbol)
  return [
    `held for ${context.horizon}`,
    profile.risk_tolerance ? `${profile.risk_tolerance} risk` : 'no risk level given',
    context.rebuild
      ? `rebuilds your ${money(context.portfolio_value ?? 0, 'USD', 0)} portfolio, with sells`
      : profile.amount
        ? `${money(profile.amount, 'USD', 0)} to invest`
        : 'percentages only',
    ...(profile.weights === 'clean' ? ['clean percentages'] : []),
    ...(profile.skip_small_trades ? ['small sizing trades skipped'] : []),
    ...(context.untaxed_account ? ['in an account whose sales aren’t taxed'] : []),
    kinds,
    ...searched(context.web_research, outside),
    ...(added.length ? [`also weighed ${weighed(added)}`] : []),
    ...(context.first_pass
      ? [`a first pass over the whole screener shortlisted ${context.first_pass.shortlist.length}`]
      : []),
    ...(profile.sell_at_end === false
      ? [profile.recurring ? 'kept past the period, recurring' : 'kept past the period']
      : []),
    ...(profile.notes ? [`your notes: “${profile.notes}”`] : []),
    ...withContext(context.additional_context),
  ]
}

/** The tickers the person added, named when few and counted when many, so a long list
 * never fills the line. */
function weighed(symbols: string[]): string {
  return symbols.length <= ADDED_NAMED
    ? listed(symbols)
    : `${symbols.slice(0, ADDED_NAMED - 1).join(', ')}, and ${(symbols.length - ADDED_NAMED + 1).toLocaleString('en-US')} more tickers`
}

/** Most added tickers named in full. */
const ADDED_NAMED = 6

/** A note that the person added context, with its length, since it can be long. */
function withContext(text: string | null | undefined): string[] {
  return text ? [`with ${text.length.toLocaleString('en-US')} characters of your context`] : []
}

/** The settings of a portfolio review, written `outside` the app or in it, and each
 * account's own where it had them. */
export function reviewAskedFor(context: PortfolioContext, outside = false): string[] {
  const profile: Partial<PortfolioContext['profile']> = context.profile ?? {}
  const accounts = (context.accounts ?? []).filter(
    (account) => account.risk_tolerance || account.horizon_years || account.notes,
  )
  return [
    profile.risk_tolerance ? `${profile.risk_tolerance} risk` : 'no risk level given',
    profile.horizon_years ? `a ${years(profile.horizon_years)} horizon` : 'no horizon given',
    profile.cash_to_invest
      ? `${money(profile.cash_to_invest, 'USD', 0)} of new cash`
      : 'no new cash',
    profile.fractional_shares
      ? profile.round_shares
        ? 'fractional shares, rounded where close'
        : 'fractional shares'
      : 'whole shares',
    ...searched(context.web_research, outside),
    ...(context.screener_candidates?.length
      ? [`weighed ${context.screener_candidates.length} screener candidates`]
      : []),
    ...(profile.notes ? [`your notes: “${profile.notes}”`] : []),
    ...withContext(context.additional_context),
    ...accounts.map(
      (account) =>
        `${account.account}: ${listed(
          [
            account.risk_tolerance ? `${account.risk_tolerance} risk` : '',
            account.horizon_years ? `a ${years(account.horizon_years)} horizon` : '',
            account.notes ? `“${account.notes}”` : '',
          ].filter(Boolean),
        )}`,
    ),
  ]
}
