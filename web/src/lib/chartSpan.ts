// Measuring a stretch of an equity chart: the zoom's presets and what a stretch gained.

import type { EquityPoint } from '../api/types'

/** The first and last points of a stretch, as indexes into the chart's points. */
export type Span = [number, number]

/** The zoom's quick choices, each a number of trading days back from the last point. */
export const SPAN_PRESETS: { label: string; name: string; days: number }[] = [
  { label: '1D', name: 'Last trading day', days: 1 },
  { label: '1W', name: 'Last week', days: 5 },
  { label: '1M', name: 'Last month', days: 21 },
  { label: '3M', name: 'Last three months', days: 63 },
  { label: '6M', name: 'Last six months', days: 126 },
  { label: '1Y', name: 'Last year', days: 252 },
]

/** The presets shorter than the whole series, ending at its last point. */
export function presetSpans(count: number): { label: string; name: string; span: Span }[] {
  return SPAN_PRESETS.filter((preset) => preset.days < count - 1).map((preset) => ({
    label: preset.label,
    name: preset.name,
    span: [count - 1 - preset.days, count - 1],
  }))
}

/** One line's move across a stretch: in dollars on the chart's starting amount, and as a
 * fraction of where it stood at the stretch's start. Null where it has no price. */
export interface LineMove {
  dollars: number | null
  change: number | null
}

export interface SpanMeasure {
  strategy: LineMove
  benchmark: LineMove
  /** The strategy's change less the benchmark's. */
  excess: number | null
  /** The strategy's largest fall from a high within the stretch, as a negative fraction. */
  drop: number | null
}

function move(from: number | undefined, to: number | undefined, start: number): LineMove {
  if (from == null || to == null || !Number.isFinite(from) || !Number.isFinite(to) || from <= 0)
    return { dollars: null, change: null }
  return { dollars: (to - from) * start, change: to / from - 1 }
}

/** What each line did from the first point of the stretch to its last. */
export function measureSpan(
  points: EquityPoint[],
  [first, last]: Span,
  start = 10_000,
): SpanMeasure {
  const strategy = move(points[first]?.strategy, points[last]?.strategy, start)
  const benchmark = move(points[first]?.benchmark, points[last]?.benchmark, start)
  let high = -Infinity
  let drop: number | null = null
  for (const point of points.slice(first, last + 1)) {
    if (!Number.isFinite(point.strategy) || point.strategy <= 0) continue
    high = Math.max(high, point.strategy)
    drop = Math.min(drop ?? 0, point.strategy / high - 1)
  }
  return {
    strategy,
    benchmark,
    excess:
      strategy.change != null && benchmark.change != null
        ? strategy.change - benchmark.change
        : null,
    drop,
  }
}

/** Whether a stretch covers every point. */
export function isWhole([first, last]: Span, count: number): boolean {
  return first <= 0 && last >= count - 1
}
