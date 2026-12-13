import { useEffect, useMemo, useState } from 'react'
import type { EquityPoint } from '../api/types'
import { InfoTip } from '../components/InfoTip'
import { isWhole, measureSpan, presetSpans, type Span } from '../lib/chartSpan'
import { percent, shortDate, signedMoney, signedPercent, tone } from '../lib/format'
import { EquityChart, type ChartMark } from './EquityChart'

interface Props {
  points: EquityPoint[]
  /** What the first line is, such as Claude's Picks. */
  strategyLabel: string
  benchmarkLabel: string
  /** The benchmark's short name, as its stats label it. */
  benchmarkShort: string
  /** How to name the last point when it is not a close, such as "Dec 7 open". */
  lastLabel?: string
  marks?: ChartMark[]
}

/**
 * The equity chart, zoomable to any stretch (down to one trading day) and measurable: a
 * drag across it marks two days and shows what each line gained between them, in
 * dollars and percent, without changing the zoom. With no drag, a zoomed chart measures
 * the stretch it shows.
 */
export function EquityExplorer({
  points,
  strategyLabel,
  benchmarkLabel,
  benchmarkShort,
  lastLabel,
  marks,
}: Props) {
  const count = points.length
  const whole: Span = [0, Math.max(0, count - 1)]
  const [zoom, setZoom] = useState<Span>(whole)
  const [selection, setSelection] = useState<Span | null>(null)
  // A new series (another list, or the next open added) starts whole again.
  const shape = `${count}:${points[0]?.timestamp}:${points[count - 1]?.timestamp}`
  const [seen, setSeen] = useState(shape)
  if (seen !== shape) {
    setSeen(shape)
    setZoom(whole)
    setSelection(null)
  }
  // Esc clears the measure, as a click on the chart does.
  useEffect(() => {
    if (!selection) return
    const key = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSelection(null)
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [selection])

  const zoomed = !isWhole(zoom, count)
  const measured = selection ?? (zoomed ? zoom : null)
  const measure = useMemo(
    () => (measured ? measureSpan(points, measured) : null),
    // The span's two ends, not the array that holds them.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [points, measured?.[0], measured?.[1]],
  )
  const presets = presetSpans(count)
  const same = (a: Span, b: Span) => a[0] === b[0] && a[1] === b[1]
  // Each point is a close, except a last one named as an open.
  const pointName = (index: number) =>
    lastLabel && index === count - 1
      ? lastLabel
      : `${shortDate(points[index]?.timestamp.slice(0, 10))} close`

  return (
    <div className="equity-explorer">
      {count > 2 && (
        <div className="filter-row span-zoom" role="group" aria-label="Zoom the chart">
          <span className="heading-with-info span-zoom-label">
            Zoom
            <InfoTip topic="chartZoom" />
          </span>
          {presets.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className="choice-chip"
              aria-label={preset.name}
              title={preset.name}
              aria-pressed={same(zoom, preset.span)}
              onClick={() => setZoom(preset.span)}
            >
              {preset.label}
            </button>
          ))}
          <button
            type="button"
            className="choice-chip"
            aria-label="Whole period"
            title="Whole period"
            aria-pressed={!zoomed}
            onClick={() => setZoom(whole)}
          >
            All
          </button>
        </div>
      )}
      <EquityChart
        points={points}
        strategyLabel={strategyLabel}
        benchmarkLabel={benchmarkLabel}
        benchmarkShort={benchmarkShort}
        lastLabel={lastLabel}
        marks={marks}
        zoom={count > 1 ? zoom : undefined}
        onZoom={setZoom}
        selection={selection}
        onSelection={setSelection}
      />
      <div className="span-measure">
        {measured && measure ? (
          <>
            <div className="span-measure-header">
              <span>
                <span className="muted">{selection ? 'Measured: ' : 'Shown: '}</span>
                {pointName(measured[0])} → {pointName(measured[1])}
              </span>
              <span className="filter-row">
                {selection && !same(selection, zoom) && (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setZoom(selection)
                      setSelection(null)
                    }}
                  >
                    Zoom to this
                  </button>
                )}
                {selection ? (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => setSelection(null)}
                  >
                    Clear
                  </button>
                ) : (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => setZoom(whole)}
                  >
                    Show all
                  </button>
                )}
              </span>
            </div>
            <dl className="span-readout">
              <div>
                <dt className="heading-with-info">
                  {strategyLabel}
                  <InfoTip topic="spanChange" />
                </dt>
                <dd className={tone(measure.strategy.change, 2)}>
                  {signedMoney(measure.strategy.dollars)}{' '}
                  <span>({signedPercent(measure.strategy.change, 2)})</span>
                </dd>
              </div>
              <div>
                <dt className="heading-with-info">
                  {benchmarkShort}
                  <InfoTip topic="spanChange" />
                </dt>
                <dd>
                  {signedMoney(measure.benchmark.dollars)}{' '}
                  <span>({signedPercent(measure.benchmark.change, 2)})</span>
                </dd>
              </div>
              <div>
                <dt className="heading-with-info">
                  Versus {benchmarkShort}
                  <InfoTip topic="spanExcess" />
                </dt>
                <dd className={tone(measure.excess, 2)}>{signedPercent(measure.excess, 2)}</dd>
              </div>
              <div>
                <dt className="heading-with-info">
                  Largest drop
                  <InfoTip topic="spanDrop" />
                </dt>
                <dd>{percent(measure.drop, 1)}</dd>
              </div>
            </dl>
          </>
        ) : (
          count > 1 && (
            <p className="muted span-measure-hint">
              Drag across the chart to measure the change between two days.
            </p>
          )
        )}
      </div>
    </div>
  )
}
