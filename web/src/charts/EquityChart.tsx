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
}

/** Growth of $10,000 for the strategy and its benchmark, on one axis, ends labeled. */
export function EquityChart({
  points,
  start = 10_000,
  benchmarkLabel = 'Buy and hold',
  benchmarkShort = 'Hold',
  strategyLabel = 'Strategy',
  lastLabel,
}: Props) {
  const theme = useChartTheme()
  const option = useMemo(() => {
    const axis = axisStyle(theme)
    const dates = points.map((point) => point.timestamp.slice(0, 10))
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
            )
          )
        },
      },
      grid: { left: 8, right: 110, top: 12, bottom: 4, containLabel: true },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        ...axis,
        axisLabel: {
          ...axis.axisLabel,
          formatter: (_value: string, index: number) => dayName(index),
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
      ],
    }
  }, [points, start, benchmarkLabel, benchmarkShort, strategyLabel, lastLabel, theme])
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
