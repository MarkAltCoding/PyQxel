import { useId, useRef, type KeyboardEvent, type ReactNode } from 'react'
import type { PicksBenchmark, PicksResponse, PicksScope } from '../api/types'
import { usePicksChecks } from '../lib/checks'
import type { PicksUnits } from '../lib/picks'
import { ChecksNotice, SavedChecks } from './PicksChecks'
import { PicksPerformanceCard } from './PicksPerformance'
import { PicksTwinCard } from './PicksTwinCard'
import { PicksReport } from './PicksReport'

/** The sections of a selected run. */
export type RunTab = 'picks' | 'performance' | 'checks'

const TABS: { id: RunTab; label: string }[] = [
  { id: 'picks', label: 'Picks' },
  { id: 'performance', label: 'Performance' },
  { id: 'checks', label: 'Saved Checks' },
]

/**
 * A selected list of picks in three sections: Picks (the plan and its orders),
 * Performance (how it has done), and Saved Checks. Every section stays mounted, hidden
 * when not chosen, so the performance replay still gives the handoff how the limit buys
 * went, and a section keeps its place when the person comes back to it. A notice above
 * the tabs says what the newest automatic check flagged.
 */
export function PicksRun({
  response,
  tab,
  onTab,
  onCheck,
  onDelete,
  extra,
  onExtra,
  orderReview,
  units,
  onUnits,
  benchmark,
  onBenchmark,
  scope,
  onScope,
  nextOpen,
  onNextOpen,
  onOrderReview,
}: {
  response: PicksResponse
  tab: RunTab
  onTab: (tab: RunTab) => void
  /** Opens the "Run a check" options, from the automatic check's notice. */
  onCheck?: () => void
  onDelete?: (id: string) => void
  /** The next picks' additional context, which the handoff can be added to. */
  extra: string
  onExtra: (text: string) => void
  orderReview: string | null
  units: PicksUnits
  onUnits: (units: PicksUnits) => void
  benchmark: PicksBenchmark
  onBenchmark: (benchmark: PicksBenchmark) => void
  scope: PicksScope
  onScope: (scope: PicksScope) => void
  nextOpen: boolean
  onNextOpen: (on: boolean) => void
  onOrderReview: (review: string | null) => void
}) {
  const base = useId()
  const buttons = useRef<(HTMLButtonElement | null)[]>([])
  const id = response.id ?? null
  const checks = usePicksChecks(id)
  const flagged = checks.data?.checks?.length ?? 0
  const move = (event: KeyboardEvent, index: number) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
    let next = step === undefined ? undefined : (index + step + TABS.length) % TABS.length
    if (event.key === 'Home') next = 0
    if (event.key === 'End') next = TABS.length - 1
    if (next === undefined) return
    event.preventDefault()
    onTab(TABS[next]!.id)
    buttons.current[next]?.focus()
  }
  // A list never saved (the database was down) has no performance or checks to show.
  const tabs = id ? TABS : TABS.slice(0, 1)
  const panel = (which: RunTab, content: ReactNode) => (
    <div
      role="tabpanel"
      id={`${base}-panel-${which}`}
      aria-labelledby={`${base}-tab-${which}`}
      className="run-panel"
      hidden={tab !== which}
    >
      {content}
    </div>
  )
  return (
    <div className="stack" style={{ gap: 12 }}>
      {id && <ChecksNotice id={id} onOpen={() => onTab('checks')} onCheck={onCheck} />}
      {tabs.length > 1 && (
        <div role="tablist" aria-label="Parts of this list" className="run-tablist">
          {tabs.map((item, index) => (
            <button
              key={item.id}
              ref={(element) => {
                buttons.current[index] = element
              }}
              type="button"
              role="tab"
              id={`${base}-tab-${item.id}`}
              aria-selected={item.id === tab}
              aria-controls={`${base}-panel-${item.id}`}
              tabIndex={item.id === tab ? 0 : -1}
              onClick={() => onTab(item.id)}
              onKeyDown={(event) => move(event, index)}
            >
              {item.label}
              {item.id === 'checks' && flagged > 0 && (
                <>
                  {' '}
                  <span className="report-tab-count">{flagged}</span>
                </>
              )}
            </button>
          ))}
        </div>
      )}
      {panel(
        'picks',
        <PicksReport
          response={response}
          onDelete={onDelete}
          context={extra}
          onContext={onExtra}
          orderReview={orderReview}
          checks={checks.data?.checks}
          units={units}
          onUnits={onUnits}
        />,
      )}
      {id &&
        panel(
          'performance',
          <div className="stack" style={{ gap: 12 }}>
            <PicksPerformanceCard
              id={id}
              benchmark={benchmark}
              onBenchmark={onBenchmark}
              scope={scope}
              onScope={onScope}
              nextOpen={nextOpen}
              onNextOpen={onNextOpen}
              onOrderReview={onOrderReview}
            />
            {tab === 'performance' && <PicksTwinCard id={id} benchmark={benchmark} scope={scope} />}
          </div>,
        )}
      {id && panel('checks', <SavedChecks id={id} />)}
    </div>
  )
}
