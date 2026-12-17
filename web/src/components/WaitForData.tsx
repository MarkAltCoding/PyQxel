import { useId } from 'react'
import type { WaitPlan, WaitPlans } from '../api/types'
import {
  ALL_DATA,
  allDataLabel,
  fullPlan,
  IN_APP_SECONDS,
  offeredWaits,
  planOf,
  type RunExtras,
  runTime,
  runTimeLine,
  shownWait,
  waitLabel,
} from '../lib/waitForData'
import { InfoTip } from './InfoTip'

/** How long to wait for data a provider's per-minute limit holds back, with what each
 * choice would gather, when the page has worked it out. */
export function WaitForDataOption({
  seconds,
  onChange,
  disabled = false,
  plans,
  extras = { webSearch: false },
}: {
  seconds: number
  onChange: (seconds: number) => void
  disabled?: boolean
  /** What each wait would gather for this request, from the server. */
  plans?: WaitPlans
  /** The other stages the run takes in the app, for its whole time. */
  extras?: RunExtras
}) {
  // Only waits that can gather more are offered, each with how long it takes and what it
  // leaves out, where the server has worked that out, then "All data"; a longer wait chosen
  // elsewhere shows as the longest useful one.
  const background = extras.background ?? false
  const choices = offeredWaits(plans, background)
  const full = fullPlan(plans, background)
  const shown = shownWait(seconds, plans, background)
  const planFor = (wait: number) => plans?.choices?.find((plan) => plan.wait_seconds === wait)
  const fullTime = full ? runTime(full, plans, extras) : null
  const whole = runTimeLine(planOf(shown, plans, background), plans, extras)
  const selectId = useId()
  return (
    <>
      <div className="wait-for-data-option">
        <span className="heading-with-info">
          <label htmlFor={selectId}>Time to gather data</label>
          <InfoTip topic="waitForData">
            {plans && (
              <WaitPlanTable
                plans={plans}
                rows={[
                  ...choices.flatMap((choice) => {
                    const plan = planFor(choice.value)
                    return plan
                      ? [{ name: choice.label, plan, chosen: choice.value === shown }]
                      : []
                  }),
                  ...(full ? [{ name: 'All data', plan: full, chosen: shown === ALL_DATA }] : []),
                ]}
              />
            )}
          </InfoTip>
        </span>
        <select
          id={selectId}
          aria-label="Wait for more data"
          value={shown}
          disabled={disabled}
          onChange={(event) => onChange(Number(event.target.value))}
        >
          {choices.map((choice) => (
            <option key={choice.value} value={choice.value}>
              {waitLabel(choice, planFor(choice.value))}
            </option>
          ))}
          {(full || !plans?.choices) && (
            <option value={ALL_DATA}>
              {allDataLabel(full, (fullTime?.total ?? 0) > IN_APP_SECONDS)}
            </option>
          )}
        </select>
      </div>
      {whole && (
        <p className="muted run-time" aria-live="polite">
          {whole} Outside the app, the model and effort you choose there set Claude’s part.
        </p>
      )}
    </>
  )
}

/** "12 of 30" when some are left out, else "all 30". */
function share(part: number, whole: number): string {
  if (whole === 0) return '–'
  return part >= whole ? `all ${whole}` : `${part} of ${whole}`
}

function groupLine(plan: WaitPlan): string {
  return plan.groups
    .map(
      (group) =>
        `${group.name}: news for ${share(group.with_news, group.stocks)}` +
        (group.with_news
          ? ` (up to ${group.articles_each} full article${group.articles_each === 1 ? '' : 's'} and ${group.headlines_each} headlines each)`
          : '') +
        `, ratings and earnings for ${share(group.with_signals, group.stocks)}`,
    )
    .join('; ')
}

/** Each wait's figures: what the time buys, the likeliest picks or largest holdings first. */
function WaitPlanTable({
  plans,
  rows,
}: {
  plans: WaitPlans
  rows: { name: string; plan: WaitPlan; chosen: boolean }[]
}) {
  return (
    <div className="wait-plans">
      <p>
        {plans.per_minute
          ? `Your Finnhub plan answers ${plans.per_minute} requests a minute. What each choice gathers, in order of priority:`
          : 'Without a Finnhub key, news comes from Alpha Vantage’s shared feed and waiting adds nothing. What is gathered:'}
      </p>
      <ul>
        {rows.map(({ name, plan, chosen }) => (
          <li key={name} className={chosen ? 'chosen' : ''}>
            <strong>{name}</strong>
            {plan.complete ? ' (everything)' : ''}: {groupLine(plan)}. In all, up to {plan.articles}{' '}
            full company articles and {plan.headlines} company headlines, plus{' '}
            {plan.market_articles} market and deal stories in full and {plan.market_headlines}{' '}
            market headlines; {plan.calendar_days} of {plan.full_calendar_days} days of earnings
            calendar
            {(plan.peer_lists ?? 0) > 0 &&
              `; and Finnhub’s lists of competitors for ${plan.peer_lists} ${plan.peer_lists === 1 ? 'stock' : 'stocks'}, beside those the screener names`}
            .
          </li>
        ))}
      </ul>
    </div>
  )
}
