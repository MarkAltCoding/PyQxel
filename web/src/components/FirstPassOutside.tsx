import { useId, useState } from 'react'
import type { FirstPassPromptExport, FirstPassResult } from '../api/types'
import { listed } from '../lib/format'
import { modelName } from '../lib/modelName'
import {
  OUTSIDE_EFFORTS,
  storeOutsideEffort,
  storedOutsideEffort,
  type OutsideEffort,
} from '../lib/outsideClaude'
import { promptTokens } from '../lib/promptSize'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'

/**
 * Step one of weighing the whole screener outside the app: the first pass's prompts, one
 * per part of the screener, each pasted into its own chat (a cheaper model such as Sonnet
 * does well), and the answers pasted back, with the effort they were written at. The
 * shortlist they make is handed to `onMade`, for the main prompt in step two.
 */
export function FirstPassOutside({
  exportPrompts,
  importAnswers,
  made,
  onMade,
  disabled = false,
}: {
  /** The first pass's prompts, one per part, for the options chosen now. */
  exportPrompts: () => Promise<FirstPassPromptExport>
  /** The shortlist the pasted answers make, one per part, with the effort noted. */
  importAnswers: (responses: string[], effort: OutsideEffort | null) => Promise<FirstPassResult>
  /** The shortlist made from pasted answers, if one is kept. */
  made: FirstPassResult | null
  onMade: (result: FirstPassResult | null) => void
  disabled?: boolean
}) {
  const [exported, setExported] = useState<FirstPassPromptExport | null>(null)
  const [answers, setAnswers] = useState<string[]>([])
  const [copied, setCopied] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [effort, setEffort] = useState(storedOutsideEffort)
  const effortId = useId()

  const prepare = async () => {
    setBusy(true)
    setError(null)
    try {
      const found = await exportPrompts()
      setExported(found)
      setAnswers(found.parts.map(() => ''))
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }

  const copy = async (index: number, prompt: string) => {
    try {
      await navigator.clipboard.writeText(prompt)
      setCopied(index)
    } catch {
      setError(new Error('Copying was blocked by the browser; download the prompt instead.'))
    }
  }

  const download = (prompt: string, filename: string) => {
    const url = URL.createObjectURL(new Blob([prompt], { type: 'text/markdown' }))
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
    URL.revokeObjectURL(url)
  }

  const use = async () => {
    setBusy(true)
    setError(null)
    try {
      onMade(await importAnswers(answers, effort))
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack first-pass-outside" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <strong>Step 1 of 2: the first pass over the whole screener, in Sonnet</strong>
        <InfoTip topic="picksFirstPassOutside" />
      </div>
      {made ? (
        <Notice>
          The first pass is ready: {made.shortlist.length.toLocaleString()}{' '}
          {made.shortlist.length === 1 ? 'security' : 'securities'} shortlisted from{' '}
          {made.weighed.toLocaleString()}, by {modelName(made.model, made.effort)}
          {(made.dropped ?? []).length > 0 && (
            <> ({listed(made.dropped ?? [])} left out: not in its part)</>
          )}
          . Now get the main prompt in step 2, below.{' '}
          <button type="button" className="button ghost small" onClick={() => onMade(null)}>
            Make it again
          </button>
        </Notice>
      ) : (
        <>
          <p className="disclaimer">
            Paste each part’s prompt into a new chat (Sonnet is enough here, and cheaper on your
            limits), then paste each answer back below.
          </p>
          <div className="filter-row">
            <button
              type="button"
              className="button small"
              disabled={disabled || busy}
              onClick={() => void prepare()}
            >
              {busy && !exported ? 'Reading the screener…' : 'Get the first-pass prompts'}
            </button>
          </div>
          {exported && !exported.needed && (
            <Notice>
              Every eligible security is already among the candidates, so no first pass is needed:
              get the main prompt in step 2.
            </Notice>
          )}
          {exported?.parts.map((part, index) => (
            <div key={part.number} className="stack" style={{ gap: 6 }}>
              <span>
                <strong>
                  Part {part.number} of {part.of}
                </strong>
                : {part.securities.toLocaleString()} securities ({listed(part.sectors)}), naming{' '}
                {part.quota}; about {promptTokens(part.prompt).toLocaleString()} tokens
              </span>
              <div className="filter-row">
                <button
                  type="button"
                  className="button primary small"
                  onClick={() => void copy(index, part.prompt)}
                >
                  {copied === index ? 'Copied' : `Copy part ${part.number}`}
                </button>
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => download(part.prompt, part.filename)}
                >
                  Download {part.filename}
                </button>
              </div>
              <label className="field">
                <span>Claude’s answer to part {part.number}</span>
                <textarea
                  rows={3}
                  placeholder="Paste Claude’s whole answer here"
                  value={answers[index] ?? ''}
                  onChange={(event) =>
                    setAnswers(answers.map((a, i) => (i === index ? event.target.value : a)))
                  }
                />
              </label>
            </div>
          ))}
          {exported?.needed && (
            <>
              <div className="field">
                <span className="heading-with-info">
                  <label htmlFor={effortId}>First pass’s effort</label>
                  <InfoTip topic="outsideSettings" />
                </span>
                <select
                  id={effortId}
                  value={effort ?? ''}
                  onChange={(event) => {
                    const next = (event.target.value || null) as OutsideEffort | null
                    setEffort(next)
                    storeOutsideEffort(next)
                  }}
                >
                  {OUTSIDE_EFFORTS.map((choice) => (
                    <option key={choice.value} value={choice.value}>
                      {choice.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="filter-row">
                <button
                  type="button"
                  className="button primary small"
                  disabled={busy || answers.some((answer) => !answer.trim())}
                  onClick={() => void use()}
                >
                  {busy ? 'Checking…' : 'Use these answers'}
                </button>
              </div>
            </>
          )}
        </>
      )}
      {error !== null && <ErrorNotice error={error} />}
    </div>
  )
}
