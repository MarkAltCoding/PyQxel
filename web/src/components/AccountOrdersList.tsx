import { Fragment } from 'react'
import type { AccountType } from '../api/types'
import { accountTypeLabel } from '../lib/accounts'
import { money } from '../lib/format'
import type { PicksUnits } from '../lib/picks'
import { sellsNote } from '../lib/picks'
import { FRACTIONAL_SALE_NOTE, type AccountOrders } from '../lib/pickOrders'
import { InfoTip } from './InfoTip'

/** Each account's orders, when the picks were planned for each account apart: the sells
 * placed in it first, since their proceeds pay for its buys, then its buys. */
export function AccountOrdersList({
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
                    <span className="pick-sell-reason">{sell.reason}</span>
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
          {[true, false].map((buying) => {
            const placed = group.buys.filter(({ buys }) => buys === buying)
            if (placed.length === 0) return null
            const heading = !buying ? 'Keep' : group.sells.length > 0 ? 'Then buy' : 'Buy'
            return (
              <Fragment key={heading}>
                <h4 className="heading-with-info">
                  <span>{heading}</span>
                  <InfoTip topic="pickOrders" />
                </h4>
                <ol className="pick-order-steps">
                  {placed.map(({ pick, steps }) => (
                    <li key={pick.symbol}>
                      <strong>
                        {buying ? 'Buy' : 'Keep'} {pick.symbol} in {group.name}
                      </strong>
                      <ul>
                        {steps.map((step) => (
                          <li key={step}>{step}</li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ol>
              </Fragment>
            )
          })}
        </section>
      ))}
      <p className="pick-order-note">
        Money cannot move between accounts: each account’s buys are paid for by its own cash
        {rebuilt ? ' and sales, which settle the next business day' : ' and new money'}.
        {rebuilt ? ` ${sellsNote(groups.flatMap((group) => group.sells.map((s) => s.sell)))}` : ''}
        {groups.some((group) => group.sells.some((sale) => sale.fraction))
          ? ` ${FRACTIONAL_SALE_NOTE}`
          : ''}{' '}
        Written for a Fidelity account, whose order rules most brokers share.
      </p>
    </div>
  )
}
