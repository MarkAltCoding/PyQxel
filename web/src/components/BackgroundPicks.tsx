import { useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { cancelBackgroundPicks } from '../api/endpoints'
import type { BackgroundPicksStatus, PicksRequest, PortfolioSummary } from '../api/types'
import {
  BACKGROUND_PICKS_KEY,
  backgroundGoing,
  backgroundShown,
  endBackgroundNote,
  expectedDone,
  useBackgroundNoteEnded,
  useBackgroundPicks,
} from '../lib/backgroundPicks'
import { clockTime, dateTime, listed } from '../lib/format'
import { portfolioNames, promptDifferences, promptHolds } from '../lib/promptHolds'
import { longTime } from '../lib/waitForData'
import { ErrorNotice, Notice } from './Notice'

/** A note on Your Picks for a list or a prompt made in the background: waiting (with
 * Cancel), running (with when it should be done), done (with a link to it), or failed
 * (with why). */
export function BackgroundPicksNotice({ onOpen }: { onOpen: (id: string) => void }) {
  const status = useBackgroundPicks()
  const queryClient = useQueryClient()
  const [error, setError] = useState<unknown>(null)
  const data = status.data
  const ended = useBackgroundNoteEnded(data)
  if (!backgroundShown(data, undefined, ended) || !data) return null
  const cancel = async () => {
    setError(null)
    try {
      queryClient.setQueryData(BACKGROUND_PICKS_KEY, await cancelBackgroundPicks())
    } catch (failure) {
      setError(failure)
    }
  }
  return (
    <>
      <Notice tone={data.state === 'failed' ? 'warning' : undefined}>
        <BackgroundLine status={data} />
        {data.state === 'waiting' && (
          <>
            {' '}
            <button type="button" className="link-button" onClick={() => void cancel()}>
              Cancel it
            </button>
          </>
        )}
        {data.state === 'done' && data.kind === 'prompt' && (
          <>
            {' '}
            <Link to="/picks/new#outside-claude">Get it under Use Claude outside the app</Link>.
          </>
        )}
        {data.state === 'done' && data.picks_id && (
          <>
            {' '}
            <button
              type="button"
              className="link-button"
              onClick={() => {
                endBackgroundNote(data)
                onOpen(data.picks_id!)
              }}
            >
              Show them
            </button>
          </>
        )}
        {(data.state === 'done' || data.state === 'failed') && (
          <>
            {' '}
            <button type="button" className="link-button" onClick={() => endBackgroundNote(data)}>
              Dismiss
            </button>
          </>
        )}
      </Notice>
      {error !== null && <ErrorNotice error={error} />}
    </>
  )
}

/** Why a run failed, as the end of a sentence; the server's reasons often end their own. */
const ended = (error: string | null | undefined): string => {
  const why = error?.trim() || 'the run stopped early'
  return /[.!?]$/.test(why) ? why : `${why}.`
}

function BackgroundLine({ status }: { status: BackgroundPicksStatus }) {
  const time = status.estimated_seconds != null ? longTime(status.estimated_seconds) : null
  const prompt = status.kind === 'prompt'
  const what = prompt ? 'Your prompt with all the data is' : 'Your picks with all the data are'
  switch (status.state) {
    case 'waiting':
      return (
        <>
          {what} waiting to start in the background, usually within a few minutes
          {time ? `, and should take ${time}` : ''}. You may close PyQxel meanwhile.
        </>
      )
    case 'running': {
      const done = expectedDone(status)
      return (
        <>
          Gathering all the data for your {prompt ? 'prompt' : 'picks'} in the background
          {status.started_at ? ` since ${clockTime(status.started_at)}` : ''}
          {done ? `; expected by ${dateTime(done.toISOString())}` : ''}. You may close PyQxel
          {prompt ? ' meanwhile.' : ': the list joins your saved picks when it is done.'}
        </>
      )
    }
    case 'done':
      return prompt ? (
        <>
          Your prompt with all the data is ready ({dateTime(status.finished_at)})
          {status.articles_pending
            ? '. Its news articles are still to be written up in Claude outside the app.'
            : '.'}
        </>
      ) : (
        <>Your picks made in the background are ready ({dateTime(status.finished_at)}).</>
      )
    default:
      return (
        <>
          Your {prompt ? 'prompt' : 'picks'} made in the background failed: {ended(status.error)}
        </>
      )
  }
}

/** The consent asked before a list or a prompt is made in the background: its keys are
 * stored, encrypted, until it ends (for a prompt, the market data keys alone), and its
 * server time is charged at cost. */
export function BackgroundConsent({
  checked,
  onChange,
  going,
  shortfall,
  prompt = false,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  going: boolean
  /** Whether the credit may not cover the run's server time. */
  shortfall: boolean
  /** For the prompt to paste into Claude outside the app, rather than a list. */
  prompt?: boolean
}) {
  return (
    <div
      className={prompt ? 'stack background-consent' : 'card stack background-consent'}
      style={{ gap: 8 }}
    >
      <strong>
        {prompt
          ? 'For Claude outside the app: PyQxel builds the prompt, you paste it into Claude'
          : 'In the app: Claude writes the list on your Anthropic key'}
      </strong>
      <p style={{ margin: 0 }}>
        {prompt
          ? 'Gathering all the data takes longer than the app may wait, so PyQxel’s server builds the prompt instead, the same one a list made in the app would send; you may close the app, and it is ready here when done. Your Anthropic key is not stored.'
          : 'Gathering all the data takes longer than a run in the app may, so the list is made on PyQxel’s server instead; you may close the app, and it joins your saved picks when done.'}
      </p>
      {!prompt && (
        <p className="disclaimer" style={{ margin: 0 }}>
          To use Claude outside the app instead, leave this unticked and build the prompt under{' '}
          <Link to="/picks/new#outside-claude">Use Claude outside the app</Link> below, which stores
          no Anthropic key.
        </p>
      )}
      <label className="checkbox">
        <input
          type="checkbox"
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>
          {prompt
            ? 'Keep my market data keys (not my Anthropic key) on the server, encrypted, until this prompt is built; they are deleted then. Its server time is charged at cost, like the screener refresh.'
            : 'Keep my Anthropic and market data keys on the server, encrypted, until Claude has written this list in the app; they are deleted then. Its server time is charged at cost, like the screener refresh.'}
        </span>
      </label>
      {going && <Notice>Something is already being made in the background. See Your Picks.</Notice>}
      {shortfall && (
        <Notice tone="warning">
          Your credit may not cover this run’s server time, and PyQxel never runs past it.{' '}
          <Link to="/settings/billing">Add credit or turn on automatic top-ups</Link> first.
        </Notice>
      )}
    </div>
  )
}

/** Where a prompt built in the background stands, in the outside-Claude section itself:
 * waiting or gathering (it appears there when ready), ready (with what it holds, and a
 * choice of it or a new prompt from the form when `onChoose` is given), or failed. */
export function BuiltPromptNote({
  status,
  ready,
  chosen,
  onChoose,
  holds,
}: {
  status: BackgroundPicksStatus
  /** Whether the finished prompt can still be had. */
  ready: boolean
  /** Whether the prompt button gets the built prompt. */
  chosen: boolean
  /** Chooses the built prompt (true) or one made from the form now (false). */
  onChoose?: (built: boolean) => void
  /** What the prompt was asked for (`PromptHolds`). */
  holds?: ReactNode
}) {
  if (backgroundGoing(status)) {
    const done = status.state === 'running' ? expectedDone(status) : null
    return (
      <Notice>
        {status.state === 'waiting'
          ? 'Your prompt with all the data is waiting to start in the background'
          : `Gathering all the data for your prompt in the background${status.started_at ? ` since ${clockTime(status.started_at)}` : ''}`}
        {done ? `; expected by ${dateTime(done.toISOString())}` : ''}. It appears here when it is
        ready; you may close PyQxel meanwhile.
        {status.outside_articles &&
          ' Then its news articles are written up in Claude outside the app, before the prompt.'}
        {holds}
      </Notice>
    )
  }
  if (status.state === 'failed' && backgroundShown(status)) {
    return (
      <Notice tone="warning">
        Your prompt made in the background failed: {ended(status.error)}
      </Notice>
    )
  }
  if (status.state !== 'done' || !ready) return null
  return (
    <Notice>
      Your prompt built in the background is ready ({dateTime(status.finished_at)}). It holds what
      you asked when you built it.
      {status.articles_pending &&
        ' Its news articles are still to be written up: get it, then paste each batch into its own chat.'}
      {onChoose && (
        <>
          {' '}
          <button type="button" className="link-button" onClick={() => onChoose(!chosen)}>
            {chosen
              ? 'Make a new prompt from the form instead'
              : 'Use the one built in the background'}
          </button>
        </>
      )}
      {holds}
    </Notice>
  )
}

/** What a built prompt holds, in a line for each account and part, and how the form now
 * differs: a wrong tax or cash setting would change its orders without a sign. */
export function PromptHolds({
  asked,
  now,
  portfolios,
}: {
  /** What the prompt was asked for. */
  asked: PicksRequest
  /** What the form asks for now. */
  now: PicksRequest
  portfolios: readonly PortfolioSummary[]
}) {
  const nameOf = portfolioNames(portfolios)
  const differs = promptDifferences(asked, now, nameOf)
  return (
    <div className="prompt-holds">
      <dl aria-label="What the prompt holds">
        {promptHolds(asked, nameOf).map((line) => (
          <div key={line.label}>
            <dt>{line.label}</dt>
            <dd>{line.value}</dd>
          </div>
        ))}
      </dl>
      <p>
        {differs.length === 0 ? (
          'The form asks for the same now.'
        ) : (
          <>
            <strong>The form now differs</strong> in {listed(differs)}. Build a new prompt to use
            the form as it is.
          </>
        )}
      </p>
    </div>
  )
}
