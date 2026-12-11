import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { readAiStream, type AiProgress, NO_PROGRESS } from '../api/aiStream'
import { exportCheckPrompt, importClaudeCheck, streamClaudeCheck } from '../api/endpoints'
import type { CheckContext, PicksCheck } from '../api/types'
import { checksKey, usePicksChecks } from '../lib/checks'
import { keepExport, keptExport } from '../lib/exportedPrompts'
import type { OutsideEffort } from '../lib/outsideClaude'
import { ExternalClaude } from './ExternalClaude'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'
import { AiProgressDetail } from './WebSearch'

/**
 * The run's "Run a check" button, kept small beside its automatic-checks switch. Its
 * options open on click: run the Claude check in the app on your Anthropic key, or copy
 * its prompt to run outside the app and paste the answer back. A finished check opens in
 * Saved Checks (`onDone`).
 */
export function RunCheckButton({
  id,
  onDone,
  openSignal = 0,
}: {
  id: string
  onDone: () => void
  /** Bumped (by the automatic check's notice) to open the options. */
  openSignal?: number
}) {
  const queryClient = useQueryClient()
  const checks = usePicksChecks(id)
  const [open, setOpen] = useState(false)
  const [progress, setProgress] = useState<AiProgress | null>(null)
  const [error, setError] = useState<unknown>(null)
  const abort = useRef<AbortController | null>(null)
  const button = useRef<HTMLButtonElement | null>(null)
  const exportName = `picks-check-${id}`

  // The notice's link opens the options: seen here as a new signal, during render.
  const [signal, setSignal] = useState(openSignal)
  if (signal !== openSignal) {
    setSignal(openSignal)
    if (openSignal > 0) setOpen(true)
  }
  useEffect(() => {
    if (openSignal > 0) button.current?.scrollIntoView({ block: 'center' })
  }, [openSignal])
  useEffect(() => () => abort.current?.abort(), [])

  const finished = (check: PicksCheck) => {
    void queryClient.invalidateQueries({ queryKey: checksKey(id) })
    setOpen(false)
    onDone()
    return check
  }

  const run = async () => {
    const controller = new AbortController()
    abort.current = controller
    setError(null)
    setProgress(NO_PROGRESS)
    try {
      const response = await streamClaudeCheck(id, controller.signal)
      finished(await readAiStream<PicksCheck>(response, setProgress))
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure)
    } finally {
      setProgress(null)
      abort.current = null
    }
  }

  const getPrompt = async () => {
    const exported = await exportCheckPrompt(id)
    keepExport<CheckContext>(exportName, exported.context)
    return exported
  }

  const pasteAnswer = async (response: string, effort: OutsideEffort | null) => {
    const context = keptExport<CheckContext>(exportName)
    if (!context) throw new Error('Get the prompt first: the answer is saved with its data.')
    finished(await importClaudeCheck(id, { context, response, effort_used: effort }))
  }

  const data = checks.data
  if (!data?.running) return null
  const writing = progress !== null
  return (
    <div className="run-check">
      <span className="heading-with-info">
        <button
          ref={button}
          type="button"
          className="button small"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          disabled={writing}
        >
          {writing ? 'Checking…' : 'Run a check'}
        </button>
        <InfoTip topic="claudeCheck" />
      </span>
      {(open || writing) && (
        <div className="run-check-options stack" style={{ gap: 8 }}>
          {writing ? (
            <>
              <p className="muted" style={{ margin: 0 }}>
                Claude is reading the holdings’ news, filings, and earnings…
              </p>
              <AiProgressDetail progress={progress} />
              <button
                type="button"
                className="button ghost small"
                onClick={() => abort.current?.abort()}
              >
                Stop
              </button>
            </>
          ) : (
            <>
              <button type="button" className="button small" onClick={() => void run()}>
                Run it in the app
              </button>
              <p className="disclaimer" style={{ margin: 0 }}>
                On your Anthropic key, with the app’s model and effort. The model and effort are
                saved with the check.
              </p>
              <details>
                <summary>Run it outside the app (copy the prompt)</summary>
                <ExternalClaude
                  getPrompt={getPrompt}
                  onPaste={pasteAnswer}
                  askEffort
                  saveLabel="Save the check"
                  beforePrompt={
                    <p className="disclaimer" style={{ margin: 0 }}>
                      Getting the prompt takes about 15 seconds, and Claude usually answers it
                      within about ten minutes.
                    </p>
                  }
                />
              </details>
            </>
          )}
          {error !== null && <ErrorNotice error={error} />}
        </div>
      )}
    </div>
  )
}
