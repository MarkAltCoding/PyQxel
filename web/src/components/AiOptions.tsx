import type { ReactNode } from 'react'
import type { WaitPlans } from '../api/types'
import { AdditionalContextField } from './AdditionalContext'
import { WaitForDataOption } from './WaitForData'
import { WebSearchOption } from './WebSearch'

/**
 * The choices every AI report shares. How long to wait for data stays in view, since it
 * says how long the report will take before it starts; web search and context to weigh
 * fold into one row named for what is inside, whose summary always says what is chosen.
 * Where the choices have a card of their own (Claude's Picks), they are shown unfolded.
 */
export function AiOptions({
  webSearch,
  onWebSearch,
  wait,
  onWait,
  plans,
  context,
  onContext,
  disabled = false,
  firstPassSeconds = 0,
  background = false,
  folded = true,
  children,
}: {
  webSearch: boolean
  onWebSearch: (checked: boolean) => void
  wait: number
  onWait: (seconds: number) => void
  /** What each wait would gather for this request, from the server. */
  plans?: WaitPlans
  context: string
  onContext: (text: string) => void
  disabled?: boolean
  /** The first pass's estimated time, when the whole screener is weighed first. */
  firstPassSeconds?: number
  /** Whether "All data" past the app's hour may run in the background (Claude's Picks). */
  background?: boolean
  /** False shows web search and the context box in view, without the fold. */
  folded?: boolean
  /** Choices of this report's own, shown beside the shared ones. */
  children?: ReactNode
}) {
  const state = [
    webSearch ? 'Web search on' : 'Web search off',
    context.trim()
      ? `${context.length.toLocaleString('en-US')} characters of context`
      : 'No added context',
  ]
  const choices = (
    <>
      <div className="filter-row" style={{ alignItems: 'center' }}>
        <WebSearchOption checked={webSearch} onChange={onWebSearch} disabled={disabled} />
      </div>
      {children}
      <AdditionalContextField value={context} onChange={onContext} disabled={disabled} />
    </>
  )
  return (
    <>
      <div className="ai-wait">
        <WaitForDataOption
          seconds={wait}
          onChange={onWait}
          disabled={disabled}
          plans={plans}
          extras={{ webSearch, firstPassSeconds, background }}
        />
      </div>
      {folded ? (
        <details className="ai-options">
          <summary>
            <span className="ai-options-title">Web search and your own context</span>
            <span className="ai-options-state">{state.join(' · ')}</span>
          </summary>
          <div className="ai-options-body">{choices}</div>
        </details>
      ) : (
        <div className="ai-options-open">{choices}</div>
      )}
    </>
  )
}
