import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { ApiError, NetworkError } from '../api/client'

export function Notice({ children, tone }: { children: ReactNode; tone?: 'error' | 'warning' }) {
  const icon = tone === 'error' ? '!' : tone === 'warning' ? '!' : 'i'
  return (
    <div className={`notice${tone ? ` ${tone}` : ''}`} role={tone === 'error' ? 'alert' : 'status'}>
      <span className="icon" aria-hidden="true">
        {icon}
      </span>
      <div>{children}</div>
    </div>
  )
}

/** Explains a failed request, with the fix when there is one. */
export function ErrorNotice({ error }: { error: unknown }) {
  if (error instanceof NetworkError) return <Notice tone="error">{error.message}</Notice>
  if (!(error instanceof ApiError)) {
    const message = error instanceof Error ? error.message : String(error)
    return <Notice tone="error">Could not reach PyQxel: {message}</Notice>
  }
  const keys = error.status === 403 || error.status === 402
  // A key not added yet, or a plan that does not cover something, is a step to take,
  // not a failure, so it is not shown in red.
  const tone = keys ? 'warning' : 'error'
  // A message that already says where to add a key links its own "Settings" rather than
  // saying so twice.
  const [before, ...after] = error.message.split(SETTINGS)
  if (keys && after.length > 0) {
    return (
      <Notice tone={tone}>
        {before}
        <Link to="/settings">Settings</Link>
        {after.join(SETTINGS)}
      </Notice>
    )
  }
  let hint: ReactNode = null
  if (keys) {
    hint = (
      <>
        {' '}
        Your provider keys are in <Link to="/settings">Settings</Link>.
      </>
    )
  } else if (error.status === 429 && error.retryAfter) {
    hint = ` Try again in ${formatWait(error.retryAfter)}.`
  }
  return (
    <Notice tone={tone}>
      {error.message}
      {hint}
    </Notice>
  )
}

const SETTINGS = 'Settings'

function formatWait(seconds: number): string {
  if (seconds < 90) return `${Math.ceil(seconds)} seconds`
  if (seconds < 5400) return `${Math.ceil(seconds / 60)} minutes`
  return `${Math.ceil(seconds / 3600)} hours`
}
