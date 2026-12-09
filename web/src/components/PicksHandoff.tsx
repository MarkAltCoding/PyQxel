import { useState } from 'react'
import { InfoTip } from './InfoTip'

/** The note a recurring list writes for the next. Its button adds it to the next picks'
 * additional context as a labeled block, or takes that block back out; whether it is in
 * comes from the stored context itself. */
export function Handoff({
  text,
  inContext,
  onToggle,
}: {
  text: string
  /** Whether this list's handoff block is in the next picks' additional context. */
  inContext: boolean
  onToggle?: () => void
}) {
  const [copied, setCopied] = useState(false)
  return (
    <section className="stack" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <h3 style={{ margin: 0 }}>For Your Next Picks</h3>
        <InfoTip topic="picksHandoff" />
      </div>
      <p className="disclaimer" style={{ margin: 0 }}>
        Use this in the next list’s additional context, and let that list see the portfolio you
        bought these picks in, so it knows what you still hold and what to check.
      </p>
      <pre className="handoff-text">{text}</pre>
      <div className="filter-row">
        <button
          type="button"
          className="button small"
          onClick={() => {
            void navigator.clipboard
              .writeText(text)
              .then(() => setCopied(true))
              .catch(() => undefined)
          }}
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
        {onToggle && (
          <button
            type="button"
            className={`button small${inContext ? '' : ' primary'}`}
            aria-pressed={inContext}
            title={inContext ? 'Click to take it back out of the additional context.' : undefined}
            onClick={onToggle}
          >
            {inContext ? 'Added to the next picks' : 'Use in my next picks'}
          </button>
        )}
      </div>
    </section>
  )
}
