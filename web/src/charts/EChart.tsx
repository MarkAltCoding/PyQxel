import { useEffect, useRef } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, CustomChart, HeatmapChart, LineChart } from 'echarts/charts'
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'

echarts.use([
  BarChart,
  CustomChart,
  HeatmapChart,
  LineChart,
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TooltipComponent,
  VisualMapComponent,
  SVGRenderer,
])

export type ChartOption = echarts.EChartsCoreOption
/** A drawn chart, for a chart that listens to the pointer or changes its zoom itself. */
export type ChartInstance = echarts.ECharts

interface Props {
  option: ChartOption
  height: number
  /** Describes the chart for screen readers; the table view carries the values. */
  label: string
  /** Given the chart once it is drawn (and null when it goes), to listen to it. */
  onChart?: (chart: ChartInstance | null) => void
}

/** Renders an ECharts option, resizing with its container. */
export function EChart({ option, height, label, onChart }: Props) {
  const element = useRef<HTMLDivElement>(null)
  const chart = useRef<echarts.ECharts | null>(null)
  const told = useRef(onChart)
  useEffect(() => {
    told.current = onChart
  })

  useEffect(() => {
    if (!element.current) return
    const instance = echarts.init(element.current, null, { renderer: 'svg' })
    chart.current = instance
    const observer = new ResizeObserver(() => instance.resize())
    observer.observe(element.current)
    return () => {
      observer.disconnect()
      instance.dispose()
      chart.current = null
      told.current?.(null)
    }
  }, [])

  useEffect(() => {
    if (!chart.current) return
    chart.current.setOption(option, { notMerge: true })
    // Told after the first option is set, so a listener finds the axes drawn.
    told.current?.(chart.current)
  }, [option])

  return <div ref={element} className="chart" style={{ height }} role="img" aria-label={label} />
}
