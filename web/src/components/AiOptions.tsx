import type { ReactNode } from 'react'
import type { WaitPlans } from '../api/types'
import { AdditionalContextField } from './AdditionalContext'
import { WaitForDataOption } from './WaitForData'
import { WebSearchOption } from './WebSearch'

/**
 * The choices every AI report shares. How long to wait for data stays in view, since it
 * says how long the report will take before it starts; web search and context to weigh
 * fold into one row whose summary always says what is chosen.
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
  /** Choices of this report's own, shown beside the shared ones. */
  children?: ReactNode
}) {
  const state = [
    webSearch ? 'Web search on' : 'Web search off',
    context.trim()
      ? `${context.length.toLocaleString('en-US')} characters of context`
      : 'No added context',
  ]
  return (
    <>
      <div className="ai-wait">
        <WaitForDataOption
          seconds={wait}
          onChange={onWait}
          disabled={disabled}
          plans={plans}
          extras={{ webSearch, firstPassSeconds }}
        />
      </div>
      <details className="ai-options">
        <summary>
          <span className="ai-options-title">Options</span>
          <span className="ai-options-state">{state.join(' · ')}</span>
        </summary>
        <div className="ai-options-body">
          <div className="filter-row" style={{ alignItems: 'center' }}>
            <WebSearchOption checked={webSearch} onChange={onWebSearch} disabled={disabled} />
          </div>
          {children}
          <AdditionalContextField value={context} onChange={onContext} disabled={disabled} />
        </div>
      </details>
    </>
  )
}
