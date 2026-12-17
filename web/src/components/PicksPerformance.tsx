import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getPicksPerformance, getSavedPicks } from '../api/endpoints'
import type { EquityPoint, PicksBenchmark, PicksPerformance, PicksScope } from '../api/types'

type PickPerformance = NonNullable<PicksPerformance['picks']>[number]
import { ChartCard, Legend } from '../charts/ChartCard'
import { EquityTable, type ChartMark } from '../charts/EquityChart'
import { EquityExplorer } from '../charts/EquityExplorer'
import { useChartTheme } from '../charts/theme'
import { usePicksChecks } from '../lib/checks'
import { dateTime, dayOpen, money, percent, shortDate, signedPercent, tone } from '../lib/format'
import { modelName, shortModelName } from '../lib/modelName'
import { PICKS_BENCHMARKS, PICKS_LIST_KEY, PICKS_SCOPES, scopeOf } from '../lib/picks'
import { MAX_RECORD_LISTS, idleText, quickChoices, toggled } from '../lib/picksRecord'
import { ListStats, PicksRecordPanel } from './PicksStats'
import { InfoTip } from './InfoTip'
import { PicksTwinCard } from './PicksTwinCard'
import { ErrorNotice, Notice } from './Notice'
import { Segmented } from './Segmented'
import { Stat } from './Stat'
import { Card } from '../components/Card'

/** The benchmark choice both cards share. */
/** What became of a pick's orders, as a badge. */
const ORDER_STATUS: Record<
  NonNullable<PickPerformance['status']>,
  { label: string; tone: string }
> = {
  held: { label: 'Bought', tone: 'good' },
  waiting: { label: 'Order open', tone: '' },
  not_filled: { label: 'Not filled', tone: 'warning' },
  sold: { label: 'Sold early', tone: '' },
  unpriced: { label: 'No prices', tone: 'warning' },
  check_sold: { label: 'Sold on a check', tone: '' },
}

/** The "Include checks" choice: the plan alone, or adjusted by every Claude check. */
function IncludeChecks({
  checked,
  onChange,
}: {
  checked: boolean
  onChange: (on: boolean) => void
}) {
  return (
    <span className="heading-with-info">
      <label className="checkbox">
        <input
          type="checkbox"
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
        />
        Include checks
      </label>
      <InfoTip topic="picksIncludeChecks" />
    </span>
  )
}

const MARK_VERBS: Record<NonNullable<PicksPerformance['check_marks']>[number]['action'], string> = {
  sell: 'A check sold',
  trim: 'A check trimmed',
  buy: 'A check’s buy of',
  add: 'A check’s add to',
}

/** A check's sales and fills, as the chart marks them. */
function checkMarks(performance: PicksPerformance): ChartMark[] {
  return (performance.check_marks ?? []).map((mark) => {
    const sold = mark.action === 'sell' || mark.action === 'trim'
    const price = mark.price != null ? `, ${money(mark.price)}` : ''
    return {
      date: mark.date,
      kind: sold ? 'sell' : 'buy',
      label: `${MARK_VERBS[mark.action]} ${mark.symbol}${sold ? ' at the open' : ' filled'}${price}`,
    }
  })
}

export function BenchmarkChoice({
  label,
  value,
  onChange,
}: {
  label: string
  value: PicksBenchmark
  onChange: (benchmark: PicksBenchmark) => void
}) {
  return <Segmented label={label} value={value} options={PICKS_BENCHMARKS} onChange={onChange} />
}

/** Whether a rebuild's performance counts everything held before it or only Claude's
 * picks, with what that means. */
export function ScopeChoice({
  value,
  onChange,
  label = "What a rebuild's performance counts",
}: {
  value: PicksScope
  onChange: (scope: PicksScope) => void
  label?: string
}) {
  return (
    <span className="heading-with-info">
      <Segmented label={label} value={value} options={PICKS_SCOPES} onChange={onChange} />
      <InfoTip topic="picksScope" />
    </span>
  )
}

/** A list's gain since it was made, as the backtest's equity chart draws it. */
function points(performance: PicksPerformance): EquityPoint[] {
  return (performance.series ?? []).map((point) => ({
    timestamp: point.date,
    strategy: 1 + (point.picks ?? 0),
    benchmark: 1 + (point.benchmark ?? Number.NaN),
  })) as EquityPoint[]
}

function trackingNote(performance: {
  ended: boolean
  ends_on: string
  next_open?: string | null
  as_of?: string | null
}): string {
  if (performance.next_open)
    return `Period ended ${shortDate(performance.ends_on)}; measured to the ${dayOpen(performance.next_open)}`
  if (performance.ended)
    return `Holding period ended ${shortDate(performance.ends_on)}; tracking stopped then`
  // While the period runs, returns go up to the latest close, which counts from 6 p.m.
  // in New York (the server's DAILY_BAR_READY_HOUR).
  const through = performance.as_of
    ? `Through the close of ${shortDate(performance.as_of)}; updates after 6 p.m. ET each trading day · `
    : ''
  return `${through}Tracked until ${shortDate(performance.ends_on)}, when the holding period ends`
}

/**
 * How one stored list of picks has done since it was made: the list against the
 * benchmark, day by day, and each pick's gain.
 */
export function PicksPerformanceCard({
  id,
  benchmark,
  onBenchmark,
  scope,
  onScope,
  nextOpen = false,
  onNextOpen,
  onOrderReview,
  showTwin = false,
}: {
  id: string
  benchmark: PicksBenchmark
  onBenchmark: (benchmark: PicksBenchmark) => void
  scope: PicksScope
  onScope: (scope: PicksScope) => void
  /** Whether this list is measured on to the open after its period. */
  nextOpen?: boolean
  onNextOpen?: (on: boolean) => void
  /** Told how the list's limit buys went, for the next list's handoff. */
  onOrderReview?: (review: string | null) => void
  /** Whether to show the list's score-only twin beneath, from this card's answer. */
  showTwin?: boolean
}) {
  const theme = useChartTheme()
  const checks = usePicksChecks(id)
  const checked = (checks.data?.checks ?? []).some((check) => check.kind === 'claude')
  const [withChecks, setWithChecks] = useState(false)
  const adjusted = checked && withChecks
  const query = useQuery({
    queryKey: ['picks', 'performance', id, benchmark, scope, nextOpen, adjusted],
    queryFn: () => getPicksPerformance(id, benchmark, scope, nextOpen, adjusted),
  })
  const data = query.data
  const review = data?.order_review ?? null
  useEffect(() => {
    onOrderReview?.(review)
  }, [review, onOrderReview])
  const short = PICKS_BENCHMARKS.find((option) => option.value === benchmark)?.label ?? benchmark
  // Kept between renders, so the chart keeps its zoom while the card redraws.
  const series = useMemo(() => (data ? points(data) : []), [data])
  const marks = useMemo(() => (data ? checkMarks(data) : []), [data])
  // The plain answer carries the twin, measured with the list so it is priced once; with
  // the checks or the next open, or when a kept list's twin is not kept yet, the twin
  // card asks for it itself.
  const plain = !nextOpen && !adjusted
  const carried = !plain ? undefined : query.isPending ? 'waiting' : (data?.twin ?? undefined)
  return (
    <>
      <ChartCard
        id="picks-performance"
        title="How These Picks Have Done"
        collapsible={false}
        info="picksPerformance"
        subtitle={
          data
            ? `${data.start ? `Since the close of ${shortDate(data.start)}` : 'Since they were made'} · ${trackingNote(data)}`
            : undefined
        }
        actions={
          <>
            {checked && <IncludeChecks checked={withChecks} onChange={setWithChecks} />}
            {onNextOpen && (
              <span className="heading-with-info">
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={nextOpen}
                    onChange={(event) => onNextOpen(event.target.checked)}
                  />
                  Include the move to the next open
                </label>
                <InfoTip topic="picksNextOpen" />
              </span>
            )}
            {data?.rebuild && (
              <ScopeChoice
                label="What this list's performance counts"
                value={scope}
                onChange={onScope}
              />
            )}
            <BenchmarkChoice
              label="Compare these picks with"
              value={benchmark}
              onChange={onBenchmark}
            />
          </>
        }
        loading={query.isLoading}
        refreshing={query.isFetching && !query.isLoading}
        error={query.error}
        empty={
          data && (data.series ?? []).length === 0
            ? 'No prices since the picks were made yet.'
            : null
        }
        legend={
          <Legend
            items={[
              { label: 'Claude’s Picks', color: theme.series1 },
              { label: data?.benchmark_name ?? short, color: theme.series2 },
            ]}
          />
        }
        chart={
          data && series.length > 0 ? (
            <EquityExplorer
              points={series}
              strategyLabel="Claude’s Picks"
              benchmarkLabel={data.benchmark_name}
              benchmarkShort={short}
              lastLabel={data.next_open ? dayOpen(data.next_open) : undefined}
              marks={marks}
            />
          ) : undefined
        }
        table={
          data && series.length > 0 ? (
            <EquityTable
              points={series}
              strategyLabel="Claude’s Picks"
              benchmarkLabel={data.benchmark_name}
              lastLabel={data.next_open ? dayOpen(data.next_open) : undefined}
            />
          ) : undefined
        }
        footer={
          data && (
            <div className="stack" style={{ gap: 12, marginTop: 14 }}>
              <div className="stats">
                <Stat
                  label="Picks’ return"
                  info="picksReturn"
                  value={signedPercent(data.total_return)}
                  className={tone(data.total_return)}
                />
                <Stat
                  label={`${short}’s return`}
                  info="picksBenchmarkReturn"
                  value={signedPercent(data.benchmark_return)}
                />
                <Stat
                  label="Versus the benchmark"
                  info="picksExcess"
                  value={signedPercent(data.excess_return)}
                  className={tone(data.excess_return)}
                />
                {data.sales_return != null && (
                  <Stat
                    label={scope === 'picks' ? 'Sales (left out)' : 'Sales added'}
                    info="picksSalesReturn"
                    value={signedPercent(data.sales_return)}
                    className={tone(data.sales_return)}
                  />
                )}
                <Stat
                  label={
                    data.next_open
                      ? 'Tracked to the open of'
                      : data.ended
                        ? 'Tracked until (ended)'
                        : 'Tracked until'
                  }
                  info="picksTracking"
                  value={shortDate(data.next_open ?? data.ends_on)}
                />
              </div>
              {(data.order_cost != null || data.idle_money != null || data.turnover != null) && (
                <div className="stats">
                  {data.turnover != null && (
                    <Stat
                      label="Planned turnover"
                      info="picksTurnover"
                      value={percent(data.turnover, 1)}
                    />
                  )}
                  {data.order_cost != null && (
                    <Stat
                      label="Orders vs. market buys"
                      info="picksOrderCost"
                      value={signedPercent(data.order_cost)}
                      className={tone(data.order_cost)}
                    />
                  )}
                  {data.idle_money != null && (
                    <Stat
                      label="Cash left idle"
                      info="picksIdleCash"
                      value={
                        data.idle_money > 0 && data.idle_sessions
                          ? percent(data.idle_money, 0)
                          : 'None'
                      }
                      detail={
                        data.idle_money > 0 && data.idle_sessions
                          ? idleText(data.idle_money, data.idle_sessions).replace(/^\S+ /, '')
                          : undefined
                      }
                    />
                  )}
                </div>
              )}
              {data.stats && <ListStats stats={data.stats} short={short} />}
              {data.notice && <Notice tone="warning">{data.notice}</Notice>}
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Pick</th>
                      <th className="num">Weight</th>
                      <th className="num">Bought at</th>
                      <th className="num">Latest</th>
                      <th className="num">
                        <span className="heading-with-info">
                          Gain
                          <InfoTip topic="pickGain" />
                        </span>
                      </th>
                      <th className="num">Added to the list</th>
                      <th>
                        <span className="heading-with-info">
                          Orders
                          <InfoTip topic="pickOrderStatus" />
                        </span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {(data.picks ?? []).map((pick, index) => (
                      <tr key={`${pick.source ?? 'pick'}-${pick.symbol}-${index}`}>
                        <td>
                          {pick.symbol}
                          {pick.source === 'check_buy' && (
                            <div className="pick-order-note">
                              Check buy
                              {pick.bought_after ? ` of ${shortDate(pick.bought_after)}` : ''}
                            </div>
                          )}
                          {pick.switched_to && (
                            <span className="muted">
                              {pick.added_to_pick
                                ? ` → added to ${pick.switched_to}`
                                : ` → bought ${pick.switched_to} instead`}
                            </span>
                          )}
                        </td>
                        <td className="num">{percent(pick.weight, 0)}</td>
                        <td className="num">{money(pick.start_price)}</td>
                        <td className="num">{money(pick.latest_price)}</td>
                        <td className={`num ${tone(pick.gain) ?? ''}`}>
                          {signedPercent(pick.gain)}
                        </td>
                        <td className={`num ${tone(pick.contribution) ?? ''}`}>
                          {signedPercent(pick.contribution)}
                        </td>
                        <td>
                          <span className={`badge ${ORDER_STATUS[pick.status ?? 'held'].tone}`}>
                            {/* Held with no fill: owned before the list, not bought for it. */}
                            {(pick.status ?? 'held') === 'held' && !pick.filled_on
                              ? 'Held'
                              : ORDER_STATUS[pick.status ?? 'held'].label}
                          </span>
                          {pick.note && <div className="pick-order-note">{pick.note}</div>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )
        }
      />
      {showTwin && <PicksTwinCard id={id} benchmark={benchmark} scope={scope} carried={carried} />}
    </>
  )
}

/**
 * Every stored list of picks, newest first, with how each has done, as the backtester
 * lists its saved backtests. A row opens that list in full.
 */
export function SavedPicksCard({
  openedId,
  onOpen,
  onDelete,
  benchmark,
  onBenchmark,
  scope,
  onScope,
  others,
  onListScope,
  performance = true,
  onPerformance,
}: {
  /** Whether to show how the lists have done (the benchmark, the returns, and the track
   * record): with the run's Performance tab alone, so the other tabs keep only what finds,
   * opens, and deletes a list. The choices are kept while hidden. */
  performance?: boolean
  /** Opens the Performance tab, offered while the performance parts are hidden. */
  onPerformance?: () => void
  /** The list shown above, marked in the table. */
  openedId: string | null
  onOpen: (id: string) => void
  onDelete: (id: string) => void
  benchmark: PicksBenchmark
  onBenchmark: (benchmark: PicksBenchmark) => void
  /** The scope for every list, chosen with one switch. */
  scope: PicksScope
  onScope: (scope: PicksScope) => void
  /** The lists chosen apart, measured in the other scope. */
  others: string[]
  onListScope: (id: string, scope: PicksScope) => void
}) {
  const flipped = [...others].sort()
  const [withChecks, setWithChecks] = useState(false)
  const saved = useQuery({
    queryKey: [...PICKS_LIST_KEY, 'performance', benchmark, scope, flipped, withChecks],
    queryFn: () => getSavedPicks(benchmark, scope, flipped, withChecks),
    placeholderData: (previous) => previous,
  })
  const items = saved.data?.items ?? []
  const short = PICKS_BENCHMARKS.find((option) => option.value === benchmark)?.label ?? benchmark
  // The lists the track record measures: every one until the person chooses.
  const [chosen, setChosen] = useState<string[] | null>(null)
  const known = new Set(items.map((item) => item.id))
  const selected = (chosen ?? items.map((item) => item.id))
    .filter((id) => known.has(id))
    .slice(0, MAX_RECORD_LISTS)
  const choices = quickChoices(items)
  // The whole history of the newest recurring list's holding period, beyond the lists
  // shown here.
  const [wholeHistory, setWholeHistory] = useState(false)
  const routine = items.find((item) => item.recurring && item.horizon_weeks != null)
  const history =
    wholeHistory && routine?.horizon_weeks != null
      ? { horizonWeeks: routine.horizon_weeks, horizon: routine.horizon }
      : null
  const choose = (ids: string[]) => {
    setWholeHistory(false)
    setChosen(ids)
  }
  const rebuilds = items.some((item) => item.rebuild)
  return (
    <Card title="Saved Claude’s Picks" id="saved-picks" aria-busy={saved.isFetching}>
      <div className="card-header">
        <div className="heading-with-info">
          <h2>Saved Claude’s Picks</h2>
          <InfoTip topic="savedPicks" />
        </div>
      </div>
      {!performance && items.length > 0 && (
        <p className="muted" style={{ marginTop: 0 }}>
          How these lists have done, and their track record, are on the{' '}
          {onPerformance ? (
            <button type="button" className="link-button" onClick={onPerformance}>
              Performance tab
            </button>
          ) : (
            'Performance tab'
          )}
          .
        </p>
      )}
      {performance && items.length > 0 && (
        <div className="filter-row card-filters">
          <IncludeChecks checked={withChecks} onChange={setWithChecks} />
          {rebuilds && (
            <ScopeChoice
              label="What every rebuild's performance counts"
              value={scope}
              onChange={onScope}
            />
          )}
          <BenchmarkChoice
            label="Compare saved picks with"
            value={benchmark}
            onChange={onBenchmark}
          />
        </div>
      )}
      {saved.error !== null && <ErrorNotice error={saved.error} />}
      {performance && saved.data?.notice && <Notice tone="warning">{saved.data.notice}</Notice>}
      {saved.isLoading && (
        <div className="empty">
          <div className="spinner" style={{ margin: '0 auto' }} />
        </div>
      )}
      {saved.data && items.length === 0 && (
        <div className="empty">Lists of picks Claude makes for you are saved here.</div>
      )}
      {items.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                {performance && (
                  <th>
                    <span className="heading-with-info">
                      Compare
                      <InfoTip topic="picksRecord" />
                    </span>
                  </th>
                )}
                <th>Made</th>
                <th>Held for</th>
                <th>Picks</th>
                <th>Written by</th>
                {performance && (
                  <>
                    <th className="num">
                      <span className="heading-with-info">
                        Return
                        <InfoTip topic="picksReturn" />
                      </span>
                    </th>
                    <th className="num">
                      <span className="heading-with-info">
                        {short}
                        <InfoTip topic="picksBenchmarkReturn" />
                      </span>
                    </th>
                    <th className="num">
                      <span className="heading-with-info">
                        Versus
                        <InfoTip topic="picksExcess" />
                      </span>
                    </th>
                    {rebuilds && (
                      <th>
                        <span className="heading-with-info">
                          Counts
                          <InfoTip topic="picksScope" />
                        </span>
                      </th>
                    )}
                    <th>
                      <span className="heading-with-info">
                        Tracked until
                        <InfoTip topic="picksTracking" />
                      </span>
                    </th>
                  </>
                )}
                <th>
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item, index) => (
                <tr
                  key={item.id}
                  className="clickable"
                  aria-current={
                    item.id === openedId || (openedId === null && index === 0) ? 'true' : undefined
                  }
                  onClick={() => onOpen(item.id)}
                >
                  {performance && (
                    <td onClick={(event) => event.stopPropagation()}>
                      <input
                        type="checkbox"
                        aria-label={`Include the list of ${dateTime(item.generated_at)} in the track record`}
                        checked={selected.includes(item.id)}
                        onChange={() => choose(toggled(selected, item.id))}
                      />
                    </td>
                  )}
                  <td>
                    <button
                      type="button"
                      className="link-button"
                      onClick={(event) => {
                        event.stopPropagation()
                        onOpen(item.id)
                      }}
                    >
                      {dateTime(item.generated_at)}
                    </button>
                  </td>
                  <td>
                    {item.horizon}
                    {item.risk_tolerance ? ` · ${item.risk_tolerance}` : ''}
                  </td>
                  <td>{item.symbols.join(', ')}</td>
                  <td title={modelName(item.model, item.effort)}>
                    {shortModelName(item.model, item.effort)}
                  </td>
                  {performance && (
                    <>
                      <td className={`num ${tone(item.total_return) ?? ''}`}>
                        {signedPercent(item.total_return)}
                      </td>
                      <td className="num">{signedPercent(item.benchmark_return)}</td>
                      <td className={`num ${tone(item.excess_return) ?? ''}`}>
                        {signedPercent(item.excess_return)}
                      </td>
                      {rebuilds && (
                        <td onClick={(event) => event.stopPropagation()}>
                          {item.rebuild ? (
                            <select
                              aria-label={`What the list of ${dateTime(item.generated_at)} counts`}
                              value={scopeOf(item.id, scope, others)}
                              onChange={(event) =>
                                onListScope(item.id, event.target.value as PicksScope)
                              }
                            >
                              {PICKS_SCOPES.map((option) => (
                                <option key={option.value} value={option.value}>
                                  {option.label}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <span className="muted">Picks only (no rebuild)</span>
                          )}
                        </td>
                      )}
                      <td className="muted">
                        {shortDate(item.ends_on)}
                        {item.ended ? ' (ended)' : ''}
                      </td>
                    </>
                  )}
                  <td>
                    <button
                      type="button"
                      className="button ghost small danger"
                      onClick={(event) => {
                        event.stopPropagation()
                        onDelete(item.id)
                      }}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {performance && items.length > 0 && (
        <div id="picks-record" className="stack" style={{ gap: 10, marginTop: 16 }}>
          <div className="heading-with-info">
            <h3>Track Record of the Chosen Lists</h3>
            <InfoTip topic="picksRecord" />
          </div>
          <div className="filter-row" role="group" aria-label="Choose lists quickly">
            {choices.map((choice) => (
              <button
                key={choice.key}
                type="button"
                className="choice-chip"
                aria-pressed={
                  history === null &&
                  choice.ids.length === selected.length &&
                  choice.ids.every((id) => selected.includes(id))
                }
                onClick={() => choose(choice.ids)}
              >
                {choice.label}
              </button>
            ))}
            {routine && (
              <span className="heading-with-info">
                <button
                  type="button"
                  className="choice-chip"
                  aria-pressed={history !== null}
                  onClick={() => setWholeHistory(true)}
                >
                  {`Whole history, held ${routine.horizon}`}
                </button>
                <InfoTip topic="picksWholeHistory" />
              </span>
            )}
          </div>
          <PicksRecordPanel
            ids={selected}
            benchmark={benchmark}
            scope={scope}
            others={others}
            includeChecks={withChecks}
            history={history}
          />
        </div>
      )}
    </Card>
  )
}
