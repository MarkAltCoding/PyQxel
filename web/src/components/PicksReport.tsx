import { useQuery } from '@tanstack/react-query'
import { getPicksScorecard } from '../api/endpoints'
import type { PicksCheck, PicksResponse } from '../api/types'
import { picksAskedFor } from '../lib/askedFor'
import { dateTime, listed, money, shortDate } from '../lib/format'
import {
  gapNote,
  handoffBlock,
  checksText,
  handoffWithOrders,
  scorecardText,
  hasHandoff,
  withHandoff,
  withoutHandoff,
} from '../lib/handoff'
import { modelName, writtenOutside } from '../lib/modelName'
import { keptHoldings, sellsNote, type PicksUnits } from '../lib/picks'
import {
  accountOrders,
  FRACTIONAL_SALE_NOTE,
  needsBuy,
  plannedByAccount,
  sellsFractions,
  sellSteps,
  sizingChange,
} from '../lib/pickOrders'
import { AccountOrdersList } from './AccountOrdersList'
import { InfoTip } from './InfoTip'
import { Notice } from './Notice'
import { PickCard } from './PickCard'
import { Handoff } from './PicksHandoff'
import { PlanRiskLine } from './PlanRiskLine'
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
import { ReportSources } from './WebSearch'

const UNITS: { value: PicksUnits; label: string }[] = [
  { value: 'dollars', label: 'Dollars' },
  { value: 'percent', label: 'Percentages' },
]

/** A list of Claude's Picks as written: its orders, each pick, the handoff to the next
 * list, the market view, what was passed over, and what to weigh before buying. */
export function PicksReport({
  response,
  onDelete,
  context: extra,
  onContext,
  orderReview,
  checks,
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
  /** The list's checks, whose flags and advice the handoff carries. */
  checks?: readonly PicksCheck[]
  /** Whether orders are shown in dollars or percentages. */
  units: PicksUnits
  onUnits: (units: PicksUnits) => void
}) {
  const { report, context } = response
  const figures = new Map((response.securities ?? []).map((stock) => [stock.symbol, stock]))
  const scale = Math.max(0.01, ...report.picks.map((pick) => pick.weight))
  // A rebuilt portfolio is sized from its own value; new picks from the amount given.
  const rebuilt = context.rebuild === true
  // Written in Claude outside the app, which its model's name says.
  const outside = writtenOutside(response.model)
  const amount = rebuilt ? context.portfolio_value : context.profile.amount
  const holdings = new Map((context.holdings ?? []).map((holding) => [holding.symbol, holding]))
  /** What is held of a pick, in dollars; a money-market fund is cash, not a holding. */
  const heldOf = (symbol: string) => {
    const holding = holdings.get(symbol)
    return holding?.money_market ? 0 : (holding?.value ?? 0)
  }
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
  // A recurring list also hands on PyQxel's scorecard of the routine's recent lists. The
  // handoff is complete without it, so a failure leaves it out.
  const recurring = context.profile.recurring === true
  const scorecard = useQuery({
    queryKey: ['picks', 'scorecard', response.id],
    queryFn: () => getPicksScorecard(response.id ?? ''),
    enabled: recurring && !!response.id,
    retry: false,
  })
  const handedOn = handoffWithOrders(
    report.handoff,
    recurring ? orderReview : null,
    checksText(checks),
    recurring ? scorecardText(scorecard.data) : null,
  )
  const gap = gapNote(response.generated_at, context.horizon_weeks)
  const handoffText = handedOn && gap ? `${gap}\n\n${handedOn}` : handedOn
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
          {report.limits_notice && <Notice>{report.limits_notice}</Notice>}
          {response.plan_risk && (
            <PlanRiskLine risk={response.plan_risk} tolerance={context.profile.risk_tolerance} />
          )}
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
                    <span className="pick-sell-reason">{sell.reason}</span>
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
                {sellsFractions(sells, holdings) ? ` ${FRACTIONAL_SALE_NOTE}` : ''}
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
                buys={
                  byAccount
                    ? groups.some((g) =>
                        g.buys.some((b) => b.buys && b.pick.symbol === pick.symbol),
                      )
                    : needsBuy(pick.weight, amount, rebuilt ? heldOf(pick.symbol) : undefined)
                }
                afterSales={rebuilt && sells.some((sell) => sell.order_type !== 'limit')}
                changed={sizingChange(pick, report, context, shownUnits)}
                placed={
                  byAccount
                    ? (pick.allocations ?? [])
                        .filter((place) => place.weight > 0)
                        .map((place) => ({
                          name: accountName.get(place.portfolio) ?? `Portfolio ${place.portfolio}`,
                          dollars: place.dollars ?? null,
                          weight: place.weight,
                        }))
                    : undefined
                }
                held={rebuilt ? heldOf(pick.symbol) : undefined}
              />
            ))}
          </ol>
          {!byAccount && (
            <p className="pick-order-note">
              The orders are written for a Fidelity account, whose order rules most brokers share.
            </p>
          )}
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
    <ReportSources research={context.web_research}>
      <article className="report">
        <AskedFor
          items={picksAskedFor(context, outside)}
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
        <p className="disclaimer" style={{ marginTop: 16 }}>
          Written by {modelName(response.model, response.effort)} ·{' '}
          {dateTime(response.generated_at)}
          {response.cached && !outside && ' · a saved copy of the same request, not billed again'}
          {response.usage && !(outside && response.usage.dollars < 0.01) && (
            <>
              {' '}
              · cost{' '}
              {response.usage.dollars < 0.01
                ? 'under $0.01'
                : `about ${money(response.usage.dollars)}`}
              {outside ? ' on your key, for its articles' : response.cached ? ' when made' : ''}{' '}
              <InfoTip topic="picksUsage" />
            </>
          )}{' '}
          · {response.disclaimer}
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
    </ReportSources>
  )
}
