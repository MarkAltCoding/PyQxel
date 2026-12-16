import { useMemo, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getPicksRecord, getTrackRecord } from '../api/endpoints'
import type {
  EquityPoint,
  PicksBenchmark,
  PicksScope,
  PicksListStats,
  PicksRecord,
  RiskStats,
} from '../api/types'
import { EquityExplorer } from '../charts/EquityExplorer'
import { number, percent, shortDate, signedPercent, tone } from '../lib/format'
import { PICKS_BENCHMARKS } from '../lib/picks'
import { idleText } from '../lib/picksRecord'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { Stat } from './Stat'

/** A ratio, two decimals, or a dash when there is none. */
const ratio = (value: number | null | undefined) => number(value, 2)

/** "−12.3% (SPY −8.1%)": the picks' figure with the benchmark's beside it. */
function beside(
  own: string,
  bench: string | null,
  short: string,
): { value: string; detail?: string } {
  return bench === null ? { value: own } : { value: own, detail: `${short} ${bench}` }
}

/**
 * The risk measures of a list or a record beside the benchmark's: the drawdown always,
 * and the ratios once there are about a month of trading days, else a line saying why
 * they are missing.
 */
export function RiskStatsGrid({
  picks,
  benchmark,
  short,
  waitNote,
  leading,
}: {
  picks: RiskStats
  benchmark?: RiskStats | null
  short: string
  /** What to say while there are too few days for the ratios. */
  waitNote: string
  /** Tiles shown first in the same grid, so no tile sits alone on a row. */
  leading?: ReactNode
}) {
  const hasRatios = picks.volatility != null
  const drawdown = beside(
    percent(picks.max_drawdown),
    benchmark ? percent(benchmark.max_drawdown) : null,
    short,
  )
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="stats">
        {leading}
        <Stat label="Max drawdown" info="maxDrawdown" {...drawdown} />
        {hasRatios && (
          <>
            <Stat
              label="Volatility (yearly)"
              info="annualizedVolatility"
              {...beside(
                percent(picks.volatility),
                benchmark?.volatility != null ? percent(benchmark.volatility) : null,
                short,
              )}
            />
            <Stat
              label="Sharpe ratio"
              info="sharpe"
              {...beside(
                ratio(picks.sharpe_ratio),
                benchmark?.sharpe_ratio != null ? ratio(benchmark.sharpe_ratio) : null,
                short,
              )}
              className={tone(picks.sharpe_ratio)}
            />
            <Stat
              label="Sortino ratio"
              info="sortino"
              {...beside(
                ratio(picks.sortino_ratio),
                benchmark?.sortino_ratio != null ? ratio(benchmark.sortino_ratio) : null,
                short,
              )}
            />
            <Stat label={`Beta to ${short}`} info="beta" value={ratio(picks.beta)} />
            <Stat
              label="Alpha (yearly)"
              info="picksAlpha"
              value={signedPercent(picks.alpha)}
              className={tone(picks.alpha)}
            />
            <Stat
              label="Information ratio"
              info="picksInformationRatio"
              value={ratio(picks.information_ratio)}
              className={tone(picks.information_ratio)}
            />
          </>
        )}
      </div>
      {!hasRatios && (
        <p className="disclaimer heading-with-info">
          <span>{waitNote}</span>
          <InfoTip topic="picksRatiosWait" />
        </p>
      )}
    </div>
  )
}

/** One list's measures beyond its return: picks that beat the benchmark, the best and
 * worst pick, and its risk. */
export function ListStats({ stats, short }: { stats: PicksListStats; short: string }) {
  const days = stats.picks.trading_days
  return (
    <RiskStatsGrid
      picks={stats.picks}
      benchmark={stats.benchmark}
      short={short}
      waitNote={`The ratios need about 20 trading days; this list has ${days}. Choose several lists in the track record below to measure them together.`}
      leading={
        <>
          <Stat
            label={`Picks that beat ${short}`}
            info="picksHitRate"
            value={stats.priced ? `${stats.beat_benchmark} of ${stats.priced}` : '—'}
          />
          {stats.best_symbol && (
            <Stat
              label="Best pick"
              info="picksBestWorst"
              value={stats.best_symbol}
              detail={signedPercent(stats.best_gain)}
              className={tone(stats.best_gain)}
            />
          )}
          {stats.worst_symbol && stats.worst_symbol !== stats.best_symbol && (
            <Stat
              label="Worst pick"
              info="picksBestWorst"
              value={stats.worst_symbol}
              detail={signedPercent(stats.worst_gain)}
              className={tone(stats.worst_gain)}
            />
          )}
        </>
      }
    />
  )
}

/** A record's gain since its first day, as the backtest's equity chart draws it. */
function points(record: PicksRecord): EquityPoint[] {
  return (record.series ?? []).map((point) => ({
    timestamp: point.date,
    strategy: 1 + (point.picks ?? 0),
    benchmark: 1 + (point.benchmark ?? Number.NaN),
  })) as EquityPoint[]
}

/**
 * The chosen lists measured together: how many beat the benchmark, their average excess
 * return, the record's return, its chart, and its risk.
 */
export function PicksRecordPanel({
  ids,
  benchmark,
  scope = 'portfolio',
  others = [],
  includeChecks = false,
  history = null,
}: {
  ids: string[]
  benchmark: PicksBenchmark
  scope?: PicksScope
  /** The lists chosen apart, measured in the other scope. */
  others?: string[]
  /** Whether each list is adjusted by its Claude checks. */
  includeChecks?: boolean
  /** Instead of `ids`, every recurring list held this long, from the first one on. */
  history?: { horizonWeeks: number; horizon: string } | null
}) {
  const sorted = [...ids].sort()
  const flipped = others.filter((id) => sorted.includes(id)).sort()
  const weeks = history?.horizonWeeks ?? null
  const record = useQuery({
    queryKey:
      weeks != null
        ? ['picks', 'track-record', weeks, benchmark, scope, includeChecks]
        : ['picks', 'record', sorted, benchmark, scope, flipped, includeChecks],
    queryFn: () =>
      weeks != null
        ? getTrackRecord(benchmark, scope, includeChecks, weeks, true)
        : getPicksRecord(sorted, benchmark, scope, flipped, includeChecks),
    enabled: weeks != null || sorted.length > 0,
  })
  const short = PICKS_BENCHMARKS.find((option) => option.value === benchmark)?.label ?? benchmark
  const data = record.data
  const series = useMemo(() => (data ? points(data) : []), [data])
  if (weeks == null && sorted.length === 0)
    return (
      <p className="muted">Tick lists above, or use a quick choice, to measure them together.</p>
    )
  return (
    <div className="stack" style={{ gap: 12 }} aria-busy={record.isFetching}>
      {record.error !== null && <ErrorNotice error={record.error} />}
      {history && data && (
        <p className="muted heading-with-info" style={{ margin: 0 }}>
          <span>
            {data.first_made
              ? `Every recurring list held ${history.horizon}, ${data.lists} ${data.lists === 1 ? 'list' : 'lists'} since ${shortDate(data.first_made)}.`
              : `No recurring list held ${history.horizon} yet.`}
          </span>
          <InfoTip topic="picksWholeHistory" />
        </p>
      )}
      {record.isLoading && <div className="spinner" />}
      {data && (
        <>
          <div className="stats">
            <Stat
              label={`Lists that beat ${short}`}
              info="picksWinRate"
              value={data.measured ? `${data.beat_benchmark} of ${data.measured}` : '—'}
            />
            <Stat
              label="Average versus the benchmark"
              info="picksAverageExcess"
              value={signedPercent(data.average_excess)}
              detail={data.excess_spread != null ? `± ${percent(data.excess_spread)}` : undefined}
              className={tone(data.average_excess)}
            />
            <Stat
              label="Record’s return"
              info="picksReturn"
              value={signedPercent(data.total_return)}
              detail={
                data.benchmark_return != null
                  ? `${short} ${signedPercent(data.benchmark_return)}`
                  : undefined
              }
              className={tone(data.total_return)}
            />
          </div>
          {(data.series ?? []).length > 1 && (
            <EquityExplorer
              points={series}
              strategyLabel="Chosen lists"
              benchmarkLabel={data.benchmark_name}
              benchmarkShort={short}
            />
          )}
          {data.picks && (
            <RiskStatsGrid
              picks={data.picks}
              benchmark={data.benchmark_stats}
              short={short}
              waitNote={`The ratios need about 20 trading days of held lists; these have ${data.picks.trading_days}. Weekly lists reach that in about four weeks.`}
            />
          )}
          {data.notice && <Notice tone="warning">{data.notice}</Notice>}
          {data.average_turnover != null && <RecordTurnover record={data} />}
          {(data.order_costs ?? []).length > 0 && <RecordOrderCosts record={data} />}
        </>
      )}
    </div>
  )
}

/** How much of the portfolio the chosen lists planned to trade: per list on average, and
 * over a year at that pace. */
function RecordTurnover({ record }: { record: PicksRecord }) {
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <h4 style={{ margin: 0 }}>How Much the Lists Traded</h4>
        <InfoTip topic="picksRecordTurnover" />
      </div>
      <div className="stats">
        <Stat
          label="Turnover per list"
          info="picksTurnover"
          value={percent(record.average_turnover, 1)}
        />
        {record.annual_turnover != null && (
          <Stat
            label="Turnover per year"
            info="picksRecordTurnover"
            value={percent(record.annual_turnover, 0)}
          />
        )}
      </div>
    </div>
  )
}

/** What the chosen lists' buy orders gained or cost against market buys, summed, and each
 * list's, oldest first, to show whether tuning the limits is working. */
function RecordOrderCosts({ record }: { record: PicksRecord }) {
  const costs = record.order_costs ?? []
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <h4 style={{ margin: 0 }}>How the Buy Orders Did</h4>
        <InfoTip topic="picksRecordOrderCost" />
      </div>
      <div className="stats">
        <Stat
          label="Orders vs. market buys, summed"
          info="picksRecordOrderCost"
          value={signedPercent(record.order_cost)}
          className={tone(record.order_cost)}
        />
        <Stat
          label="Idle cash per list"
          info="picksIdleCash"
          value={
            record.idle_sessions == null
              ? 'None'
              : `${number(record.idle_sessions, 1)} ${record.idle_sessions === 1 ? 'session' : 'sessions'}`
          }
          detail="As if all its money sat idle that long"
        />
      </div>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Measured from the close of</th>
              <th className="num">
                <span className="heading-with-info">
                  Orders vs. market
                  <InfoTip topic="picksOrderCost" />
                </span>
              </th>
              <th className="num">
                <span className="heading-with-info">
                  Cash left idle
                  <InfoTip topic="picksIdleCash" />
                </span>
              </th>
            </tr>
          </thead>
          <tbody>
            {costs.map((cost) => (
              <tr key={cost.id}>
                <td>{cost.start ? shortDate(cost.start) : '—'}</td>
                <td className={`num ${tone(cost.order_cost) ?? ''}`}>
                  {signedPercent(cost.order_cost)}
                </td>
                <td className="num">{idleText(cost.idle_money, cost.idle_sessions)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
