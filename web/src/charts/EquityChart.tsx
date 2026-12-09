import { useMemo } from 'react'
import type { EquityPoint } from '../api/types'
import { money, shortDate, signedPercent } from '../lib/format'
import { EChart } from './EChart'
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
}: Props) {
  const theme = useChartTheme()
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
      grid: { left: 8, right: 110, top: 12, bottom: 4, containLabel: true },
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
                formatter: (_value: string, index: number) => dates[index]!.slice(0, 4),
              }
            : { formatter: (_value: string, index: number) => dayName(index) }),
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
      dataZoom: [{ type: 'inside', zoomOnMouseWheel: 'ctrl' }],
      series: [
        {
          name: strategyLabel,
          type: 'line',
          data: points.map((point) => point.strategy * start),
          showSymbol: false,
          lineStyle: { width: 2, color: theme.series1 },
          itemStyle: { color: theme.series1 },
          endLabel: endLabel(strategyLabel === 'Strategy' ? 'Strategy' : 'Picks'),
          z: 3,
        },
        {
          name: benchmarkLabel,
          type: 'line',
          data: points.map((point) => point.benchmark * start),
          showSymbol: false,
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
  }, [points, start, benchmarkLabel, benchmarkShort, strategyLabel, lastLabel, marks, theme])
  return (
    <EChart
      option={option}
      height={320}
      label={`Growth of $10,000: ${strategyLabel.toLowerCase()} and ${benchmarkLabel}`}
    />
  )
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
