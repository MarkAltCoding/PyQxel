import { useId, useState, type ReactNode } from 'react'
import { ApiError } from '../api/client'
import {
  OUTSIDE_EFFORTS,
  storeOutsideEffort,
  storedOutsideEffort,
  type OutsideEffort,
} from '../lib/outsideClaude'
import { money } from '../lib/format'
import { LONG_PROMPT_TOKENS, leastApiCost, promptTokens } from '../lib/promptSize'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'

export interface ExportedPrompt {
  prompt: string
  filename: string
  /** The tokens the server counted (or estimated) in the prompt, where it measured them. */
  prompt_tokens?: number | null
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
  askEffort = false,
  firstStep,
  waitingForFirstStep = false,
}: {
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
}) {
  const [exported, setExported] = useState<ExportedPrompt | null>(null)
  const [loading, setLoading] = useState(false)
  const [copied, setCopied] = useState(false)
  const [answer, setAnswer] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [effort, setEffort] = useState(storedOutsideEffort)
  const effortId = useId()
  const locked = Boolean(firstStep) && waitingForFirstStep
  const note = (next: OutsideEffort | null) => {
    setEffort(next)
    storeOutsideEffort(next)
  }

  const prepare = async () => {
    setLoading(true)
    setError(null)
    setCopied(false)
    try {
      setExported(await getPrompt())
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
      setAnswer('')
      setSaved(true)
    } catch (failure) {
      setError(failure)
    } finally {
      setSaving(false)
    }
  }

  return (
    <details className="external-claude">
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
          Get the prompt for your own Claude plan: no Anthropic key needed, it saves money, and you
          choose the model and effort.
          {askEffort &&
            ' Highly recommended for long waits, which gather much more data: a large prompt can cost dollars a run on an API key, and nothing extra on your plan.'}
        </span>
      </summary>
      <div className="stack" style={{ gap: 12, marginTop: 10 }}>
        {firstStep && <section className="outside-step">{firstStep}</section>}
        <MainStep stepped={Boolean(firstStep)}>
          {firstStep && (
            <div className="stack" style={{ gap: 4 }}>
              <strong>Step 2 of 2: the main pass, in your best model (such as Opus)</strong>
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
              <p className="disclaimer">
                Copy the exact prompt the app would send, with the same data, into a new chat on
                claude.ai (or attach the file), then paste Claude’s whole answer below. It costs no
                API credit and does not count against your AI limits.
              </p>
              {webSearch !== undefined && (
                <Notice tone="warning">
                  {webSearch ? (
                    <>
                      One difference from the app: the web search. In the app, PyQxel searches the
                      web first and lists every source under the report as a numbered link. Outside
                      it, the prompt tells Claude it may use outside information and to search the
                      web itself, which it can do only if web search is on in that chat (the +
                      button’s tools on claude.ai). Its sources are then named in the text of its
                      answer, not listed under the report. Uncheck “Let Claude search the web” to
                      keep it to PyQxel’s data.
                    </>
                  ) : (
                    <>
                      “Let Claude search the web” is unchecked, so the prompt tells Claude to use
                      only PyQxel’s data and not search the web.
                    </>
                  )}
                </Notice>
              )}
              <div className="filter-row" style={{ alignItems: 'center' }}>
                <button
                  type="button"
                  className="button small"
                  disabled={disabled || loading}
                  onClick={() => void prepare()}
                >
                  {loading
                    ? 'Gathering the data…'
                    : exported
                      ? 'Get a fresh prompt'
                      : 'Get the prompt'}
                </button>
                {exported && (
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
              {exported && askEffort && (
                <p className="disclaimer">
                  On an Anthropic key, sending this prompt once would cost at least{' '}
                  {money(leastApiCost(tokensOf(exported)))} on Opus 5.5, before Claude’s answer; on
                  your Claude plan it costs nothing extra.
                </p>
              )}
              {exported && tokensOf(exported) > LONG_PROMPT_TOKENS && (
                <Notice tone="warning">
                  This prompt is long, about {tokensOf(exported).toLocaleString()} tokens, because
                  it holds all the data the app gives Claude. Some claude.ai plans may not take that
                  much in one chat. If Claude says it is too long, attach the downloaded file in a
                  new chat; if that is refused too, write the report in the app on your Anthropic
                  key, which has room for it.
                </Notice>
              )}
              {exported && (
                <label className="field">
                  <span className="visually-hidden">Prompt for Claude</span>
                  <textarea className="prompt-preview" rows={6} readOnly value={exported.prompt} />
                </label>
              )}
              <label className="field">
                <span>Claude’s answer</span>
                <textarea
                  rows={4}
                  placeholder="Paste Claude’s whole answer here"
                  value={answer}
                  onChange={(event) => {
                    setAnswer(event.target.value)
                    setSaved(false)
                  }}
                />
              </label>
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
                    onChange={(event) => note((event.target.value || null) as OutsideEffort | null)}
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
        </MainStep>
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
