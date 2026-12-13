import { useEffect, useMemo, useRef, useState } from 'react'
import type { EquityPoint } from '../api/types'
import { money, shortDate, signedPercent } from '../lib/format'
import type { Span } from '../lib/chartSpan'
import { EChart, type ChartInstance } from './EChart'
import { axisStyle, escapeHtml, tooltipRow, tooltipStyle, useChartTheme } from './theme'

interface Props {
  points: EquityPoint[]
  start?: number
  /** What the benchmark is, such as holding every stock equally. */
  benchmarkLabel?: string
  /** The benchmark's short name, at the end of its line. */
  benchmarkShort?: string
  /** What the first line is, such as Claude's Picks. */
  strategyLabel?: string
  /** How to name the last point when it is not a close, such as "Dec 7 open". */
  lastLabel?: string
  /** Events marked on the first line, such as a check's sales and buys. */
  marks?: ChartMark[]
  /**
   * The points shown, first and last, when the chart can be zoomed and measured: a slider
   * under it picks any stretch, and a drag across it marks one to measure.
   */
  zoom?: Span
  onZoom?: (zoom: Span) => void
  /** The stretch marked by a drag, shaded; null when none is. */
  selection?: Span | null
  onSelection?: (selection: Span | null) => void
}

/** An event marked on the first line on its day, named in the tooltip. */
export interface ChartMark {
  /** The day, as YYYY-MM-DD; marked on the first point on or after it. */
  date: string
  label: string
  kind: 'sell' | 'buy'
}

/** Growth of $10,000 for the strategy and its benchmark, on one axis, ends labeled. */
export function EquityChart({
  points,
  start = 10_000,
  benchmarkLabel = 'Buy and hold',
  benchmarkShort = 'Hold',
  strategyLabel = 'Strategy',
  lastLabel,
  marks = [],
  zoom,
  onZoom,
  selection = null,
  onSelection,
}: Props) {
  const theme = useChartTheme()
  const explore = zoom !== undefined
  const [chart, setChart] = useState<ChartInstance | null>(null)
  const option = useMemo(() => {
    const axis = axisStyle(theme)
    const dates = points.map((point) => point.timestamp.slice(0, 10))
    const years = new Set(dates.map((date) => date.slice(0, 4)))
    const yearTicks = years.size >= 3
    // The first point of each year after the first, thinned so labels stay apart.
    const step = Math.ceil(years.size / 10)
    const yearStarts = new Set(
      dates
        .map((date, index) =>
          index > 0 && date.slice(0, 4) !== dates[index - 1]!.slice(0, 4) ? index : -1,
        )
        .filter((index) => index > 0)
        .filter((index) => Number(dates[index]!.slice(0, 4)) % step === 0),
    )
    // Each mark on the first point on or after its day, as the series may be thinned.
    const marked = new Map<number, ChartMark[]>()
    for (const mark of marks) {
      const index = dates.findIndex((day) => day >= mark.date)
      if (index >= 0) marked.set(index, [...(marked.get(index) ?? []), mark])
    }
    const dayName = (index: number) =>
      lastLabel && index === dates.length - 1 ? lastLabel : shortDate(dates[index])
    const endLabel = (name: string) => ({
      show: true,
      color: theme.textSecondary,
      fontSize: 11,
      formatter: (params: { value: number }) => `${name} ${money(params.value, 'USD', 0)}`,
    })
    return {
      animation: false,
      textStyle: { fontFamily: theme.font },
      tooltip: {
        trigger: 'axis',
        // Kept inside the chart, so on a phone it never runs off the screen.
        confine: true,
        ...tooltipStyle(theme),
        formatter: (params: { dataIndex: number }[]) => {
          const point = points[params[0]?.dataIndex ?? -1]
          if (!point) return ''
          return (
            `<div>${escapeHtml(dayName(params[0]?.dataIndex ?? -1))}</div>` +
            tooltipRow(
              theme.series1,
              money(point.strategy * start, 'USD', 0),
              `${strategyLabel} (${signedPercent(point.strategy - 1)})`,
            ) +
            tooltipRow(
              theme.series2,
              money(point.benchmark * start, 'USD', 0),
              `${benchmarkLabel} (${signedPercent(point.benchmark - 1)})`,
            ) +
            (marked.get(params[0]?.dataIndex ?? -1) ?? [])
              .map((mark) => `<div>${escapeHtml(mark.label)}</div>`)
              .join('')
          )
        },
      },
      // Room under the axis for the slider, when the chart has one.
      grid: { left: 8, right: 110, top: 12, bottom: explore ? 48 : 4, containLabel: true },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        ...axis,
        // Over two years or more, a label at each year's first day, named for its year;
        // over less, the chart's own spacing of dates.
        axisLabel: {
          ...axis.axisLabel,
          ...(yearTicks
            ? {
                interval: (index: number) => yearStarts.has(index),
                formatter: (value: string) => value.slice(0, 4),
              }
            : {
                // Named by the date itself: a label's index counts from the zoom's start.
                formatter: (value: string) =>
                  lastLabel && value === dates[dates.length - 1] ? lastLabel : shortDate(value),
              }),
        },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: true,
        ...axis,
        axisLine: { show: false },
        axisLabel: { ...axis.axisLabel, formatter: (v: number) => money(v, 'USD', 0) },
      },
      dataZoom: explore
        ? [
            // A drag measures instead of moving the chart; the slider moves it, and a pinch
            // or Ctrl with the wheel zooms. One day, two points, is the closest zoom.
            {
              type: 'inside',
              zoomOnMouseWheel: 'ctrl',
              moveOnMouseMove: false,
              minValueSpan: 1,
            },
            {
              type: 'slider',
              minValueSpan: 1,
              height: 22,
              bottom: 6,
              showDetail: false,
              brushSelect: false,
              borderColor: theme.grid,
              fillerColor: 'rgba(128, 128, 128, 0.12)',
              dataBackground: {
                lineStyle: { color: theme.axis },
                areaStyle: { color: theme.grid },
              },
              selectedDataBackground: {
                lineStyle: { color: theme.series1 },
                areaStyle: { color: theme.seq100 },
              },
              handleStyle: { color: theme.surface, borderColor: theme.axis },
              moveHandleStyle: { color: theme.axis },
              textStyle: { color: theme.textSecondary },
            },
          ]
        : [{ type: 'inside', zoomOnMouseWheel: 'ctrl', minValueSpan: 1 }],
      series: [
        {
          id: 'strategy',
          name: strategyLabel,
          type: 'line',
          data: points.map((point) => point.strategy * start),
          showSymbol: points.length <= FEW_POINTS,
          lineStyle: { width: 2, color: theme.series1 },
          itemStyle: { color: theme.series1 },
          endLabel: endLabel(strategyLabel === 'Strategy' ? 'Strategy' : 'Picks'),
          z: 3,
        },
        {
          id: 'benchmark',
          name: benchmarkLabel,
          type: 'line',
          data: points.map((point) => point.benchmark * start),
          showSymbol: points.length <= FEW_POINTS,
          lineStyle: { width: 2, color: theme.series2 },
          itemStyle: { color: theme.series2 },
          endLabel: endLabel(benchmarkShort),
        },
        ...(marked.size > 0
          ? [
              {
                // Symbols alone, on the first line's points: a line series, which every
                // chart here already loads, with its line hidden.
                name: 'Checks',
                type: 'line',
                data: points.map((point, index) => {
                  const found = marked.get(index)
                  if (!found) return null
                  return {
                    value: point.strategy * start,
                    itemStyle: {
                      color: found.some((mark) => mark.kind === 'sell')
                        ? theme.criticalMark
                        : theme.goodMark,
                    },
                  }
                }),
                showAllSymbol: true,
                symbol: 'diamond',
                symbolSize: 11,
                lineStyle: { width: 0 },
                connectNulls: false,
                tooltip: { show: false },
                z: 4,
              },
            ]
          : []),
      ],
    }
  }, [
    points,
    start,
    benchmarkLabel,
    benchmarkShort,
    strategyLabel,
    lastLabel,
    marks,
    theme,
    explore,
  ])

  // The zoom chosen outside the chart (a preset, or zooming to a marked stretch), set on
  // it, and again after a new option redraws it. Skipped when the chart already shows it,
  // so the slider's own moves, told back through onZoom, never interrupt its drag.
  const [zoomStart, zoomEnd] = zoom ?? [0, 0]
  useEffect(() => {
    if (!chart || !explore) return
    const shown = shownSpan(chart)
    if (shown && shown[0] === zoomStart && shown[1] === zoomEnd) return
    chart.dispatchAction({ type: 'dataZoom', startValue: zoomStart, endValue: zoomEnd })
  }, [chart, option, explore, zoomStart, zoomEnd])

  // The marked stretch, shaded on the first line's series.
  const [selectedStart, selectedEnd] = selection ?? [-1, -1]
  useEffect(() => {
    if (!chart || !explore) return
    const dates = points.map((point) => point.timestamp.slice(0, 10))
    chart.setOption({
      series: [
        {
          id: 'strategy',
          markArea: {
            silent: true,
            itemStyle: {
              color: theme.seq100,
              opacity: 0.55,
              borderColor: theme.axis,
              borderWidth: 1,
            },
            data:
              selectedStart >= 0 && dates[selectedStart] && dates[selectedEnd]
                ? [[{ xAxis: dates[selectedStart] }, { xAxis: dates[selectedEnd] }]]
                : [],
          },
        },
      ],
    })
  }, [chart, option, explore, points, theme, selectedStart, selectedEnd])

  // The pointer: a drag across the plot marks a stretch, a click clears it, and the
  // slider's moves are told back as the zoom.
  const told = useRef({ onZoom, onSelection })
  useEffect(() => {
    told.current = { onZoom, onSelection }
  })
  useEffect(() => {
    if (!chart) return
    // Dots on both lines while few enough points are shown to keep them apart, so a
    // short stretch reads as points rather than labels floating at a level.
    let dotted = points.length <= FEW_POINTS
    const dots = () => {
      const shown = shownSpan(chart)
      const few = (shown ? shown[1] - shown[0] + 1 : points.length) <= FEW_POINTS
      if (few === dotted) return
      dotted = few
      chart.setOption({
        series: [
          { id: 'strategy', showSymbol: few },
          { id: 'benchmark', showSymbol: few },
        ],
      })
    }
    dots()
    chart.on('datazoom', dots)
    return () => {
      chart.off('datazoom', dots)
    }
  }, [chart, option, points])
  useEffect(() => {
    if (!chart || !explore) return
    const zr = chart.getZr()
    let anchor: number | null = null
    let moved = false
    // The point under x, kept within the points shown.
    const pointAt = (x: number): number | null => {
      const shown = shownSpan(chart)
      const value = Number(chart.convertFromPixel({ xAxisIndex: 0 }, x))
      if (!shown || !Number.isFinite(value)) return null
      return Math.min(shown[1], Math.max(shown[0], Math.round(value)))
    }
    const down = (event: { offsetX: number; offsetY: number }) => {
      if (!chart.containPixel({ gridIndex: 0 }, [event.offsetX, event.offsetY])) return
      anchor = pointAt(event.offsetX)
      moved = false
    }
    const move = (event: { offsetX: number }) => {
      if (anchor === null) return
      const here = pointAt(event.offsetX)
      if (here === null || here === anchor) return
      moved = true
      told.current.onSelection?.(here > anchor ? [anchor, here] : [here, anchor])
    }
    const up = () => {
      if (anchor !== null && !moved) told.current.onSelection?.(null)
      anchor = null
    }
    const zoomed = () => {
      const shown = shownSpan(chart)
      if (shown) told.current.onZoom?.(shown)
    }
    zr.on('mousedown', down)
    zr.on('mousemove', move)
    zr.on('mouseup', up)
    // A drag let go outside the chart ends there too.
    window.addEventListener('mouseup', up)
    chart.on('datazoom', zoomed)
    return () => {
      zr.off('mousedown', down)
      zr.off('mousemove', move)
      zr.off('mouseup', up)
      window.removeEventListener('mouseup', up)
      chart.off('datazoom', zoomed)
    }
  }, [chart, explore])

  return (
    <EChart
      option={option}
      height={explore ? 360 : 320}
      label={`Growth of $10,000: ${strategyLabel.toLowerCase()} and ${benchmarkLabel}`}
      onChart={setChart}
    />
  )
}

/** At most this many points shown, the lines get a dot at each. */
const FEW_POINTS = 40

/** The first and last points the chart shows, as its zoom has them. */
function shownSpan(chart: ChartInstance): Span | null {
  const zooms = (chart.getOption() as { dataZoom?: { startValue?: number; endValue?: number }[] })
    .dataZoom
  const first = zooms?.[0]
  if (first?.startValue == null || first.endValue == null) return null
  return [Math.round(first.startValue), Math.round(first.endValue)]
}

export function EquityTable({
  points,
  start = 10_000,
  benchmarkLabel = 'Buy and hold',
  strategyLabel = 'Strategy',
  lastLabel,
}: Omit<Props, 'benchmarkShort'>) {
  // Every bar would be thousands of rows; month-ends keep the table readable.
  const rows = points.filter((point, index) => {
    const next = points[index + 1]
    return !next || next.timestamp.slice(0, 7) !== point.timestamp.slice(0, 7)
  })
  return (
    <table className="data">
      <thead>
        <tr>
          <th>Month end</th>
          <th className="num">{strategyLabel}</th>
          <th className="num">{benchmarkLabel}</th>
        </tr>
      </thead>
      <tbody>
        {rows.reverse().map((point, index) => (
          <tr key={point.timestamp}>
            <td>
              {lastLabel && index === 0 ? lastLabel : shortDate(point.timestamp.slice(0, 10))}
            </td>
            <td className="num">{money(point.strategy * start, 'USD', 0)}</td>
            <td className="num">{money(point.benchmark * start, 'USD', 0)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
