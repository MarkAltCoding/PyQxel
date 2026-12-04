import type { WaitPlan, WaitPlans } from '../api/types'
import {
  effectiveWait,
  offeredWaits,
  type RunExtras,
  runTimeLine,
  WAIT_CHOICES,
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
  // Only waits that can gather more are offered, each with how long it takes, where the
  // server has worked that out; a longer wait chosen elsewhere shows as the longest useful.
  const choices = offeredWaits(plans)
  const shown = effectiveWait(seconds, plans)
  const planFor = (wait: number) => plans?.choices?.find((plan) => plan.wait_seconds === wait)
  const whole = runTimeLine(planFor(shown), plans, extras)
  return (
    <>
      <span className="heading-with-info wait-for-data-option">
        <label className="field inline">
          <span>Time to gather data</span>
          <select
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
          </select>
        </label>
        <InfoTip topic="waitForData">
          {plans && <WaitPlanTable plans={plans} chosen={seconds} />}
        </InfoTip>
      </span>
      {whole && (
        <p className="muted run-time" aria-live="polite">
          {whole} Outside the app, the model and effort you choose there set Claude’s part.
        </p>
      )}
    </>
  )
}

function label(seconds: number): string {
  return WAIT_CHOICES.find((choice) => choice.value === seconds)?.label ?? `${seconds} seconds`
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
function WaitPlanTable({ plans, chosen }: { plans: WaitPlans; chosen: number }) {
  return (
    <div className="wait-plans">
      <p>
        {plans.per_minute
          ? `Your Finnhub plan answers ${plans.per_minute} requests a minute. What each choice gathers, in order of priority:`
          : 'Without a Finnhub key, news comes from Alpha Vantage’s shared feed and waiting adds nothing. What is gathered:'}
      </p>
      <ul>
        {plans.choices
          .filter((plan) => plan.adds !== false)
          .map((plan) => (
            <li key={plan.wait_seconds} className={plan.wait_seconds === chosen ? 'chosen' : ''}>
              <strong>{label(plan.wait_seconds)}</strong>
              {plan.complete ? ' (everything)' : ''}: {groupLine(plan)}. In all, up to{' '}
              {plan.articles} full company articles and {plan.headlines} company headlines, plus{' '}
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
