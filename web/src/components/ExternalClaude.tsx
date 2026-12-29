import { useId, useState, type ReactNode } from 'react'
import { ApiError } from '../api/client'
import {
  OUTSIDE_EFFORTS,
  READ_WHOLE_ASK,
  storeOutsideEffort,
  storedOutsideEffort,
  type OutsideEffort,
} from '../lib/outsideClaude'
import {
  keepExport,
  keptExport,
  markExportSaved,
  settleUnowned,
  useExportRefused,
  useUnownedExports,
} from '../lib/exportedPrompts'
import { CLAUDE_ADVICE } from '../lib/claudeAdvice'
import { money } from '../lib/format'
import { LONG_PROMPT_TOKENS, leastApiCost, promptTokens } from '../lib/promptSize'
import { InfoTip } from './InfoTip'
import type { InfoKey } from '../lib/glossary'
import { ErrorNotice, Notice } from './Notice'

export interface ExportedPrompt {
  prompt: string
  filename: string
  /** The tokens the server counted (or estimated) in the prompt, where it measured them. */
  prompt_tokens?: number | null
  /** A warning to show with the prompt, such as its data being out of date. */
  notice?: string | null
  /** Whether a step must come before the prompt is pasted (`promptStep`), such as writing
   * up its news articles outside the app: until then the prompt is not offered. */
  pending?: boolean
  /** What that step made of the prompt, shown above it once done. */
  stepNote?: string | null
  /** Something to do with this prompt outside the app, shown beside it. */
  note?: string | null
}

/** The answer pasted under `name` and not yet saved. */
const keptAnswer = (name: string | undefined): string => {
  const kept = name ? keptExport<string>(`${name}.answer`) : null
  return typeof kept === 'string' ? kept : ''
}

/** Takes back what an older version kept, then reads the page again with it in place. */
function keepUnowned(): void {
  settleUnowned(true)
  window.location.reload()
}

/** The prompt's tokens: the server's measure where it gave one, else an estimate. */
const tokensOf = (exported: ExportedPrompt): number =>
  exported.prompt_tokens != null
    ? Math.round(exported.prompt_tokens / 1000) * 1000
    : promptTokens(exported.prompt)

/**
 * Using Claude outside the app instead of on the account's API key: get exactly the
 * prompt the app would send, take it to Claude, and paste Claude's answer back to be
 * checked and saved as if the app had written it.
 */
export function ExternalClaude({
  getPrompt,
  onPaste,
  saveLabel = 'Save answer',
  disabled = false,
  webSearch,
  openingInfo,
  askEffort = false,
  firstStep,
  waitingForFirstStep = false,
  id,
  beforePrompt,
  promptLabel,
  opening,
  promptStep,
  keepAs,
}: {
  /** The name the pasted answer is kept under in this browser until it is saved, one per
   * kind of prompt, so a reload or a sign-out loses none of it. */
  keepAs?: string
  /** The step a `pending` prompt needs, drawn in its place; `finish` puts the prompt it
   * makes in place of the pending one, and the step can be gone back to. */
  promptStep?: (exported: ExportedPrompt, finish: (next: ExportedPrompt) => void) => ReactNode
  /** A message for the person to send with the prompt in their own chat, such as who made
   * it and that the decisions are theirs. It is never part of the prompt itself. */
  opening?: string
  /** The section's id: a link ending in #id opens it. */
  id?: string
  /** Shown above the prompt's buttons, such as building it in the background first. */
  beforePrompt?: ReactNode
  /** The prompt button's name in place of "Get the prompt". */
  promptLabel?: string
  /** A step to take before the main prompt, such as the whole screener's first pass;
   * the main prompt is then step 2, in a box of its own. */
  firstStep?: ReactNode
  /** Whether the main prompt needs `firstStep` finished first: until it is, step 2 says
   * so and its prompt cannot be had. */
  waitingForFirstStep?: boolean
  /** Builds the prompt; throws to show why it cannot. */
  getPrompt: () => Promise<ExportedPrompt>
  /** Checks and keeps a pasted answer, with the effort noted for it when `askEffort`;
   * throws to show what is wrong with it. */
  onPaste: (answer: string, effort: OutsideEffort | null) => Promise<void>
  /** Whether to ask what effort the answer was written at: for the analyses (stock
   * reports, portfolio reviews, and Claude's Picks), whose performance is tracked. */
  askEffort?: boolean
  saveLabel?: string
  disabled?: boolean
  /**
   * Whether the report lets Claude use the web; the prompt then says so. Left out for
   * requests without that choice, such as the coding assistant.
   */
  webSearch?: boolean
  /** An explanation beside the opening message, such as how Claude searches there. */
  openingInfo?: InfoKey
}) {
  const [exported, setExported] = useState<ExportedPrompt | null>(null)
  // The pending prompt a step finished, to go back to it.
  const [stepFrom, setStepFrom] = useState<ExportedPrompt | null>(null)
  const [loading, setLoading] = useState(false)
  const [copied, setCopied] = useState(false)
  const [messageCopied, setMessageCopied] = useState(false)
  const [answer, setAnswer] = useState(() => keptAnswer(keepAs))
  // The section can turn to another prompt, such as another kind of report, whose own
  // unsaved answer it then shows.
  const [answerOf, setAnswerOf] = useState(keepAs)
  if (keepAs !== answerOf) {
    setAnswerOf(keepAs)
    setAnswer(keptAnswer(keepAs))
  }
  // An answer kept from before the page was opened is in view, not behind a closed section.
  const [restored] = useState(answer !== '')
  const refused = useExportRefused()
  const unowned = useUnownedExports()
  // An answer pasted before the prompt on screen was had may be to another one.
  const [answerOlder, setAnswerOlder] = useState(false)
  const type = (text: string) => {
    setAnswer(text)
    setAnswerOlder(false)
    if (keepAs) keepExport(`${keepAs}.answer`, text || null)
  }
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [effort, setEffort] = useState(storedOutsideEffort)
  const effortId = useId()
  // A link to this section (…#id) means the person wants it open. Read from the window,
  // since the section is also drawn outside a router.
  const linked = id !== undefined && window.location.hash === `#${id}`
  // Step 1 holds back a prompt not yet had. One already on screen stays, with the steps
  // it is in (its article batches), since it holds what was asked when it was made; only a
  // fresh one waits for step 1.
  const waiting = Boolean(firstStep) && waitingForFirstStep
  const locked = waiting && exported === null && !answer
  const note = (next: OutsideEffort | null) => {
    setEffort(next)
    storeOutsideEffort(next)
  }

  const prepare = async () => {
    setLoading(true)
    setError(null)
    setCopied(false)
    setMessageCopied(false)
    try {
      setStepFrom(null)
      setExported(await getPrompt())
      setAnswerOlder(answer.trim() !== '')
    } catch (failure) {
      setError(failure)
    } finally {
      setLoading(false)
    }
  }

  const copy = async () => {
    if (!exported) return
    try {
      await navigator.clipboard.writeText(exported.prompt)
      setCopied(true)
    } catch {
      setError(new Error('Copying was blocked by the browser; download the prompt instead.'))
    }
  }

  const finish = (next: ExportedPrompt) => {
    setStepFrom(exported)
    setExported(next)
    setCopied(false)
    setMessageCopied(false)
  }
  const stepping = exported !== null && Boolean(exported.pending) && promptStep !== undefined
  const long = exported !== null && tokensOf(exported) > LONG_PROMPT_TOKENS
  // A long prompt's message also asks Claude to read it whole.
  const message = opening && (long ? `${opening} ${READ_WHOLE_ASK}` : opening)

  const copyMessage = async () => {
    if (!message) return
    try {
      await navigator.clipboard.writeText(message)
      setMessageCopied(true)
    } catch {
      setError(new Error('Copying was blocked by the browser; select the message and copy it.'))
    }
  }

  const download = () => {
    if (!exported) return
    const url = URL.createObjectURL(new Blob([exported.prompt], { type: 'text/markdown' }))
    const link = document.createElement('a')
    link.href = url
    link.download = exported.filename
    link.click()
    URL.revokeObjectURL(url)
  }

  const save = async () => {
    setSaving(true)
    setError(null)
    setSaved(false)
    try {
      await onPaste(answer, askEffort ? effort : null)
      type('')
      if (keepAs) markExportSaved(keepAs)
      setSaved(true)
    } catch (failure) {
      setError(failure)
    } finally {
      setSaving(false)
    }
  }

  return (
    <details className="external-claude" id={id} open={linked || restored || undefined}>
      <summary>
        <span className="external-claude-title">
          Use Claude outside the app, without API costs
          {askEffort && (
            <span className="badge good" style={{ marginLeft: 8 }}>
              Recommended
            </span>
          )}
        </span>
        <span className="external-claude-why">
          Run the same prompt on your own Claude plan: no API cost, and you choose the model.
          {askEffort && ' Best for long waits, whose large prompts cost more on an API key.'}
        </span>
      </summary>
      <div className="stack" style={{ gap: 12, marginTop: 10 }}>
        {unowned && keepAs && (
          <Notice>
            This browser kept a prompt, or answers pasted for one, from before PyQxel noted whose
            they were. Are they yours?{' '}
            <button type="button" className="link-button" onClick={keepUnowned}>
              Yes, keep them
            </button>{' '}
            <button type="button" className="link-button" onClick={() => settleUnowned(false)}>
              No, remove them
            </button>
          </Notice>
        )}
        {/* Said once for the whole section, whatever chats its steps take. */}
        <p className="disclaimer heading-with-info">
          <span>
            In each new chat, turn Memory off under the + button before you send, so Claude relies
            on the prompt and not on what it remembers about you.
          </span>
          <InfoTip topic="outsideMemory" />
        </p>
        {firstStep && <section className="outside-step">{firstStep}</section>}
        <MainStep stepped={Boolean(firstStep)}>
          {firstStep && (
            <div className="stack" style={{ gap: 4 }}>
              <strong>Step 2 of 2: the main pass, in {CLAUDE_ADVICE.main}</strong>
              <span className="disclaimer">
                One prompt, in a new chat: it weighs the first pass’s shortlist with full data.
              </span>
            </div>
          )}
          {locked ? (
            <Notice>
              Finish step 1 first: this prompt holds the shortlist its answers make. Once they are
              pasted and used, get the prompt here.
            </Notice>
          ) : (
            <>
              <p className="disclaimer heading-with-info">
                <span>
                  Copy the prompt into a new chat on claude.ai
                  {askEffort && !firstStep ? `, in ${CLAUDE_ADVICE.main}` : ''}, then paste Claude’s
                  whole answer below.{' '}
                  {webSearch === undefined
                    ? ''
                    : webSearch
                      ? 'Turn on web search in that chat for Claude to search the web.'
                      : 'It tells Claude to use only PyQxel’s data.'}
                </span>
                <InfoTip topic="outsideClaude" />
              </p>
              {beforePrompt}
              {waiting && (
                <Notice>
                  Step 1 changed since this prompt was made, which holds the shortlist it had.
                  Finish step 1 again before getting a fresh prompt.
                </Notice>
              )}
              <div className="filter-row" style={{ alignItems: 'center' }}>
                <button
                  type="button"
                  className="button small"
                  disabled={disabled || loading || waiting}
                  onClick={() => void prepare()}
                >
                  {loading
                    ? 'Gathering the data…'
                    : exported
                      ? 'Get a fresh prompt'
                      : (promptLabel ?? 'Get the prompt')}
                </button>
                {exported && !stepping && (
                  <>
                    <button
                      type="button"
                      className="button primary small"
                      onClick={() => void copy()}
                    >
                      {copied ? 'Copied' : 'Copy prompt'}
                    </button>
                    <button type="button" className="button ghost small" onClick={download}>
                      Download {exported.filename}
                    </button>
                    <span className="disclaimer">
                      {exported.prompt.length.toLocaleString()} characters, about{' '}
                      {tokensOf(exported).toLocaleString()} tokens
                    </span>
                  </>
                )}
              </div>
              {stepping && exported && promptStep?.(exported, finish)}
              {stepFrom && exported?.stepNote && !stepping && (
                <Notice>
                  {exported.stepNote}{' '}
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setExported(stepFrom)
                      setStepFrom(null)
                    }}
                  >
                    Back to the articles
                  </button>
                </Notice>
              )}
              {exported && !stepping && askEffort && (
                <p className="disclaimer">
                  On an Anthropic key, sending this prompt once would cost at least{' '}
                  {money(leastApiCost(tokensOf(exported)))} on Opus, before Claude’s answer; on your
                  Claude plan it costs nothing extra.
                </p>
              )}
              {exported?.note && !stepping && <Notice>{exported.note}</Notice>}
              {exported?.notice && <Notice tone="warning">{exported.notice}</Notice>}
              {exported && !stepping && message && (
                <div className="opening-message">
                  <span className="heading-with-info">
                    <span className="disclaimer">Send this message with the prompt:</span>
                    {openingInfo && <InfoTip topic={openingInfo} />}
                  </span>
                  <blockquote className="read-whole-ask">{message}</blockquote>
                  <button type="button" className="button small" onClick={() => void copyMessage()}>
                    {messageCopied ? 'Message copied' : 'Copy message'}
                  </button>
                </div>
              )}
              {exported && !stepping && long && (
                <Notice tone="warning">
                  <p>
                    This prompt is long, about {tokensOf(exported).toLocaleString()} tokens, because
                    it holds all the data the app gives Claude. Anthropic publishes no size up to
                    which claude.ai reads a file whole, and PyQxel’s test prompts of 587,000 and
                    835,000 tokens were both read with code: Claude then ranks the tables by one
                    score and weighs only some of their rows itself. To have it weigh more of them,{' '}
                    {message
                      ? 'the message above asks it to read the whole file.'
                      : 'send this with the file:'}
                  </p>
                  {!message && <blockquote className="read-whole-ask">{READ_WHOLE_ASK}</blockquote>}
                  <p>
                    Pasting the prompt instead of attaching it does not help, since claude.ai keeps
                    a long paste as an attached file. If Claude says it is too long, try a new chat;
                    if that is refused too, write it in the app on your Anthropic key, which has
                    room for it.
                  </p>
                </Notice>
              )}
              {exported && !stepping && (
                <label className="field">
                  <span className="visually-hidden">Prompt for Claude</span>
                  <textarea className="prompt-preview" rows={6} readOnly value={exported.prompt} />
                </label>
              )}
              {!stepping && (
                <>
                  <label className="field">
                    <span>Claude’s answer</span>
                    <textarea
                      rows={4}
                      placeholder="Paste Claude’s whole answer here"
                      value={answer}
                      onChange={(event) => {
                        type(event.target.value)
                        setSaved(false)
                      }}
                    />
                  </label>
                  {answerOlder && (
                    <Notice tone="warning">
                      This answer was pasted before you got this prompt. Save it only if Claude
                      wrote it from this same prompt, since it is saved with this prompt’s data.
                    </Notice>
                  )}
                  {askEffort && (
                    <div className="field">
                      <span className="heading-with-info">
                        <label htmlFor={effortId}>
                          {firstStep ? 'Main pass’s effort' : 'Effort used'}
                        </label>
                        <InfoTip topic="outsideSettings" />
                      </span>
                      <select
                        id={effortId}
                        value={effort ?? ''}
                        onChange={(event) =>
                          note((event.target.value || null) as OutsideEffort | null)
                        }
                      >
                        {OUTSIDE_EFFORTS.map((choice) => (
                          <option key={choice.value} value={choice.value}>
                            {choice.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}
                  <div className="filter-row">
                    <button
                      type="button"
                      className="button primary small"
                      disabled={!answer.trim() || saving}
                      onClick={() => void save()}
                    >
                      {saving ? 'Checking…' : saveLabel}
                    </button>
                  </div>
                  {saved && <Notice>Saved.</Notice>}
                </>
              )}
            </>
          )}
        </MainStep>
        {refused && (
          <Notice tone="warning">
            This browser would not store what your answer is saved with (its storage may be full or
            blocked), so keep this page open until the answer is saved.
          </Notice>
        )}
        {error !== null &&
          (error instanceof ApiError || !(error instanceof Error) ? (
            <ErrorNotice error={error} />
          ) : (
            // Problems found here, such as a blocked clipboard, not on the server.
            <Notice tone="error">{error.message}</Notice>
          ))}
      </div>
    </details>
  )
}

/** The main prompt's part: a box of its own, as step 2, after a first step; else as it is. */
function MainStep({ stepped, children }: { stepped: boolean; children: ReactNode }) {
  if (!stepped) return <>{children}</>
  return (
    <section className="outside-step stack" style={{ gap: 12 }}>
      {children}
    </section>
  )
}
