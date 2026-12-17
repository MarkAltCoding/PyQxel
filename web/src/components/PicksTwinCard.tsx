import { useQuery } from '@tanstack/react-query'
import { getPicksTwin } from '../api/endpoints'
import type { PicksBenchmark, PicksScope, PicksTwinPerformance } from '../api/types'
import { percent, signedPercent, tone } from '../lib/format'
import { Card } from './Card'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { Stat } from './Stat'

/**
 * One list's score-only twin beside it: what rules alone would have done with the same
 * candidates on the same days, with its holdings. Never shown to Claude.
 */
export function PicksTwinCard({
  id,
  benchmark,
  scope,
  carried,
}: {
  id: string
  benchmark: PicksBenchmark
  scope: PicksScope
  /** The twin the list's performance answer carried, or 'waiting' while that answer
   * loads; without one the card asks for the twin itself. */
  carried?: PicksTwinPerformance | 'waiting'
}) {
  const query = useQuery({
    queryKey: ['picks', 'twin', id, benchmark, scope],
    queryFn: () => getPicksTwin(id, benchmark, scope),
    enabled: carried === undefined,
  })
  const data = typeof carried === 'object' ? carried : query.data
  const twin = data?.performance
  return (
    <Card id="picks-twin" title="Claude Versus Its Score-Only Twin">
      <div className="card-header">
        <div>
          <div className="heading-with-info">
            <h2>Claude Versus Its Score-Only Twin</h2>
            <InfoTip topic="picksTwin" />
          </div>
          <div className="subtitle">
            The same candidates and days, with the stocks chosen by PyQxel’s scores alone.
          </div>
        </div>
      </div>
      {(carried === 'waiting' || (carried === undefined && query.isLoading)) && (
        <p className="muted">Measuring the twin…</p>
      )}
      {carried === undefined && query.error && <ErrorNotice error={query.error} />}
      {data && !twin && (
        <Notice>
          This list has no twin: none of its candidate stocks had a score to rank them by.
        </Notice>
      )}
      {twin && (
        <div className="stack" style={{ gap: 12 }}>
          <div className="stats">
            <Stat
              label="Claude versus the twin"
              info="picksTwinListVersus"
              value={signedPercent(data.versus)}
              className={tone(data.versus)}
            />
            <Stat
              label="Twin’s return"
              info="picksTwinListReturn"
              value={signedPercent(twin.total_return)}
              detail={
                data.claude_return != null
                  ? `Claude ${signedPercent(data.claude_return)}`
                  : undefined
              }
              className={tone(twin.total_return)}
            />
            {twin.turnover != null && (
              <Stat
                label="Twin’s turnover"
                info="picksTwinListTurnover"
                value={percent(twin.turnover, 1)}
              />
            )}
          </div>
          {twin.notice && <Notice tone="warning">{twin.notice}</Notice>}
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>
                    <span className="heading-with-info">
                      Twin holds
                      <InfoTip topic="picksTwinHoldings" />
                    </span>
                  </th>
                  <th className="num">
                    <span className="heading-with-info">
                      Weight
                      <InfoTip topic="picksTwinWeight" />
                    </span>
                  </th>
                  <th className="num">
                    <span className="heading-with-info">
                      Gain
                      <InfoTip topic="pickGain" />
                    </span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {(twin.picks ?? []).map((pick) => (
                  <tr key={pick.symbol}>
                    <td>{pick.symbol}</td>
                    <td className="num">{percent(pick.weight, 0)}</td>
                    <td className={`num ${tone(pick.gain) ?? ''}`}>{signedPercent(pick.gain)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  )
}
