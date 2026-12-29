import { useId, useState } from 'react'
import type { FirstPassPromptExport, FirstPassResult } from '../api/types'
import { CLAUDE_ADVICE } from '../lib/claudeAdvice'
import { listed } from '../lib/format'
import { modelName } from '../lib/modelName'
import {
  OUTSIDE_EFFORTS,
  firstPassOpening,
  storeOutsideEffort,
  storedOutsideEffort,
  type OutsideEffort,
} from '../lib/outsideClaude'
import { LONG_PROMPT_TOKENS, promptTokens } from '../lib/promptSize'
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
  madeNote,
  disabled = false,
}: {
  /** The first pass's prompts, one per part, for the options chosen now. */
  exportPrompts: () => Promise<FirstPassPromptExport>
  /** The shortlist the pasted answers make, one per part, with the effort noted. */
  importAnswers: (responses: string[], effort: OutsideEffort | null) => Promise<FirstPassResult>
  /** The shortlist made from pasted answers, if one is kept. */
  made: FirstPassResult | null
  onMade: (result: FirstPassResult | null) => void
  /** Something to say about the kept shortlist, such as the notes having changed since. */
  madeNote?: string
  disabled?: boolean
}) {
  const [exported, setExported] = useState<FirstPassPromptExport | null>(null)
  const [answers, setAnswers] = useState<string[]>([])
  const [copied, setCopied] = useState<number | null>(null)
  // The part whose opening message was copied last.
  const [messageCopied, setMessageCopied] = useState<number | null>(null)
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
      setCopied(null)
      setMessageCopied(null)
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

  const copyMessage = async (index: number, message: string) => {
    try {
      await navigator.clipboard.writeText(message)
      setMessageCopied(index)
    } catch {
      setError(new Error('Copying was blocked by the browser; select the message and copy it.'))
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
          {madeNote && <> {madeNote}</>}
        </Notice>
      ) : (
        <>
          <p className="disclaimer">
            Paste each part’s prompt into a new chat with its message, then paste each answer back
            below. {CLAUDE_ADVICE.firstPass} is enough here: Max used about 40% of a five-hour limit
            on the whole screener.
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
          {exported?.parts.map((part, index) => {
            const tokens = promptTokens(part.prompt)
            const message = firstPassOpening(part.number, part.of, tokens > LONG_PROMPT_TOKENS)
            return (
              <div key={part.number} className="stack" style={{ gap: 6 }}>
                <span>
                  <strong>
                    Part {part.number} of {part.of}
                  </strong>
                  : {part.securities.toLocaleString()} securities ({listed(part.sectors)}), naming{' '}
                  {part.quota}; about {tokens.toLocaleString()} tokens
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
                    Download part {part.number}
                  </button>
                </div>
                <div className="opening-message">
                  <span className="disclaimer">Send this message with part {part.number}:</span>
                  <blockquote className="read-whole-ask">{message}</blockquote>
                  <button
                    type="button"
                    className="button small"
                    onClick={() => void copyMessage(index, message)}
                  >
                    {messageCopied === index ? 'Message copied' : `Copy message ${part.number}`}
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
            )
          })}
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
