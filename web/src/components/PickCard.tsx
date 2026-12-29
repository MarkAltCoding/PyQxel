import { Link } from 'react-router'
import type { ClaudePick, ScreenedStock } from '../api/types'
import { compact, money, number, percent, signedPercent } from '../lib/format'
import type { InfoKey } from '../lib/glossary'
import type { PicksUnits } from '../lib/picks'
import { orderSteps, saysReturns } from '../lib/pickOrders'
import { badgeTone } from '../lib/tones'
import { InfoTip } from './InfoTip'
import { Notice } from './Notice'

const CONVICTION_TONE = { low: 'warning', medium: 'neutral', high: 'good' } as const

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
  { field: 'return_3m', label: '3-month return', info: 'return3m', show: (v) => signedPercent(v) },
  {
    field: 'momentum_12_1',
    label: 'Momentum (12–1)',
    info: 'momentum12_1',
    show: (v) => signedPercent(v),
  },
  { field: 'volatility', label: 'Volatility', info: 'volatility', show: (v) => percent(v) },
]

/** One pick of a list: its weight, reasons, orders to place, and the screener's figures. */
export function PickCard({
  pick,
  rank,
  figures,
  amount,
  scale,
  holdingUntil,
  units,
  held,
  placed,
  changed,
  buys = true,
  afterSales = false,
}: {
  pick: ClaudePick
  rank: number
  units: PicksUnits
  /** The accounts it is bought in, by name, when the orders are shown for each account
   * above the picks instead of in each card. */
  placed?: { name: string; dollars: number | null; weight: number }[]
  /** What PyQxel's sizing changed after Claude wrote the text below, if it did. */
  changed?: string | null
  /** Whether it calls for a buy order; false for a holding only kept or trimmed. */
  buys?: boolean
  /** Whether market sales pay for the buys, which then wait for them to fill. */
  afterSales?: boolean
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
  const steps = placed
    ? []
    : orderSteps(pick, amount, price, holdingUntil, { held, units, afterSales })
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
            {pick.conviction.charAt(0).toUpperCase() + pick.conviction.slice(1)} conviction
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
        {pick.claude_weight != null && (
          <span className="heading-with-info muted">
            <span>Claude chose {percent(pick.claude_weight, 0)}</span>
            <InfoTip topic="pickClaudeWeight" />
          </span>
        )}
        <span
          className="pick-weight-bar"
          role="img"
          aria-label={`${percent(pick.weight, 0)} of the money invested`}
        >
          <span style={{ width: `${(pick.weight / scale) * 100}%` }} />
        </span>
      </div>
      {changed && (
        <div style={{ marginTop: 10 }}>
          <Notice tone="warning">{changed}</Notice>
        </div>
      )}
      <p className="pick-thesis">{pick.thesis}</p>
      <dl className="pick-plan">
        <div>
          <dt>Risk</dt>
          <dd>{pick.risk}</dd>
        </div>
        <div>
          <dt>{buys ? 'How to buy' : 'What to do'}</dt>
          <dd>{pick.entry}</dd>
        </div>
        {placed?.some((place) => place.weight > 0) && (
          <div>
            <dt className="heading-with-info">
              <span>{buys ? 'Bought in' : 'Held in'}</span>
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
              {pick.order.return_at_limit != null && !saysReturns(pick.order) && (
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
