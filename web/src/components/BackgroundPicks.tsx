import { useState } from 'react'
import { Link } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { cancelBackgroundPicks } from '../api/endpoints'
import type { BackgroundPicksStatus } from '../api/types'
import {
  BACKGROUND_PICKS_KEY,
  backgroundShown,
  expectedDone,
  useBackgroundPicks,
} from '../lib/backgroundPicks'
import { clockTime, dateTime } from '../lib/format'
import { longTime } from '../lib/waitForData'
import { ErrorNotice, Notice } from './Notice'

/** A note on Your Picks for a list made in the background: waiting (with Cancel), running
 * (with when it should be done), done (with a link to it), or failed (with why). */
export function BackgroundPicksNotice({ onOpen }: { onOpen: (id: string) => void }) {
  const status = useBackgroundPicks()
  const queryClient = useQueryClient()
  const [error, setError] = useState<unknown>(null)
  const data = status.data
  if (!backgroundShown(data) || !data) return null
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
        {data.state === 'done' && data.picks_id && (
          <>
            {' '}
            <button type="button" className="link-button" onClick={() => onOpen(data.picks_id!)}>
              Show them
            </button>
          </>
        )}
      </Notice>
      {error !== null && <ErrorNotice error={error} />}
    </>
  )
}

function BackgroundLine({ status }: { status: BackgroundPicksStatus }) {
  const time = status.estimated_seconds != null ? longTime(status.estimated_seconds) : null
  switch (status.state) {
    case 'waiting':
      return (
        <>
          Your picks with all the data are waiting to start in the background, usually within a few
          minutes{time ? `, and take ${time}` : ''}. You may close PyQxel meanwhile.
        </>
      )
    case 'running': {
      const done = expectedDone(status)
      return (
        <>
          Gathering all the data for your picks in the background
          {status.started_at ? ` since ${clockTime(status.started_at)}` : ''}
          {done ? `; expected by ${dateTime(done.toISOString())}` : ''}. You may close PyQxel: the
          list joins your saved picks when it is done.
        </>
      )
    }
    case 'done':
      return <>Your picks made in the background are ready ({dateTime(status.finished_at)}).</>
    default:
      return (
        <>Your picks made in the background failed: {status.error ?? 'the run stopped early'}.</>
      )
  }
}

/** The consent asked before a list is made in the background: its keys are stored,
 * encrypted, until it ends, and its server time is charged at cost. */
export function BackgroundConsent({
  checked,
  onChange,
  going,
  shortfall,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  going: boolean
  /** Whether the credit may not cover the run's server time. */
  shortfall: boolean
}) {
  return (
    <div className="card stack background-consent" style={{ gap: 8 }}>
      <p style={{ margin: 0 }}>
        Gathering all the data takes longer than a run in the app may, so the list is made on
        PyQxel’s server instead; you may close the app, and it joins your saved picks when done.
      </p>
      <label className="checkbox">
        <input
          type="checkbox"
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>
          Keep my Anthropic and market data keys on the server, encrypted, until this list is done;
          they are deleted then. Its server time is charged at cost, like the screener refresh.
        </span>
      </label>
      {going && <Notice>A list is already being made in the background. See Your Picks.</Notice>}
      {shortfall && (
        <Notice tone="warning">
          Your credit may not cover this run’s server time, and PyQxel never runs past it.{' '}
          <Link to="/settings/billing">Add credit or turn on automatic top-ups</Link> first.
        </Notice>
      )}
    </div>
  )
}
