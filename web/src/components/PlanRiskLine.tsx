import type { PlanRisk } from '../api/types'
import { listed, number, percent } from '../lib/format'
import { InfoTip } from './InfoTip'
import { Notice } from './Notice'

/** How many of the positions that add the most to a plan's swings are named. */
const NAMED = 3

/** A list's estimated swings and beta beside its risk tolerance's target, as advice: above
 * the target, by how much and which positions add the most. */
export function PlanRiskLine({ risk, tolerance }: { risk: PlanRisk; tolerance?: string | null }) {
  const target = risk.target ?? null
  const over = target !== null && risk.volatility > target
  const named = (risk.contributors ?? []).slice(0, NAMED).map((c) => c.symbol)
  const leftOut = risk.left_out ?? []
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div
        className="disclaimer plan-risk"
        style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px', alignItems: 'center' }}
      >
        <span className="heading-with-info">
          <span>
            Estimated swings: {percent(risk.volatility, 0)} a year
            {target !== null && tolerance
              ? `, against a ${percent(target, 0)} target for a ${tolerance} risk tolerance`
              : ''}
          </span>
          <InfoTip topic="planVolatility" />
        </span>
        {risk.beta != null && (
          <span className="heading-with-info">
            <span>Beta {number(risk.beta, 2)}</span>
            <InfoTip topic="planBeta" />
          </span>
        )}
        {leftOut.length > 0 && (
          <span>Not counted, too little price history: {listed(leftOut)}.</span>
        )}
      </div>
      {over && (
        <Notice>
          This plan may swing {number((risk.volatility - target) * 100, 1)} percentage points more a
          year than your target.
          {named.length > 0 &&
            ` ${listed(named)} ${named.length === 1 ? 'adds' : 'add'} the most.`}{' '}
          Smaller positions in them, or steadier picks, would bring it down; PyQxel changes nothing
          on its own.
        </Notice>
      )}
    </div>
  )
}
