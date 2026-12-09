// A list of picks made in the background: the nightly job makes it, so it may wait as long
// as gathering all the data takes, past the hour a run in the app may take.

import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getBackgroundPicks } from '../api/endpoints'
import type { BackgroundPicksStatus } from '../api/types'
import { LATEST_PICKS_KEY, PICKS_LIST_KEY } from './picks'

export const BACKGROUND_PICKS_KEY = ['picks', 'background'] as const

/** How often the status is asked again while a list waits or runs. */
export const BACKGROUND_POLL_MS = 60_000

/** How long a finished or failed list's note stays on Your Picks. */
const SHOWN_AFTER_MS = 24 * 3600_000

/** Whether a list is waiting for the job or being made. */
export function backgroundGoing(status: BackgroundPicksStatus | undefined): boolean {
  return status?.state === 'waiting' || status?.state === 'running'
}

/** Whether Your Picks says where the latest list stands: while it waits or runs, and for a
 * day after it ends, unless it was canceled. */
export function backgroundShown(
  status: BackgroundPicksStatus | undefined,
  now = new Date(),
): boolean {
  if (!status) return false
  if (backgroundGoing(status)) return true
  if (status.state !== 'done' && status.state !== 'failed') return false
  const ended = status.finished_at ? new Date(status.finished_at).getTime() : 0
  return now.getTime() - ended < SHOWN_AFTER_MS
}

/** When a running list should be done: its start plus the estimate, or null. */
export function expectedDone(status: BackgroundPicksStatus): Date | null {
  if (!status.started_at || status.estimated_seconds == null) return null
  return new Date(new Date(status.started_at).getTime() + status.estimated_seconds * 1000)
}

/** Where the latest list made in the background stands, asked again each minute while it
 * waits or runs; once it is done, the saved lists and the latest are loaded again. */
export function useBackgroundPicks() {
  const queryClient = useQueryClient()
  const status = useQuery({
    queryKey: BACKGROUND_PICKS_KEY,
    queryFn: getBackgroundPicks,
    refetchInterval: (query) => (backgroundGoing(query.state.data) ? BACKGROUND_POLL_MS : false),
  })
  const was = useRef(status.data?.state)
  useEffect(() => {
    const state = status.data?.state
    if (was.current !== undefined && was.current !== state && state === 'done') {
      void queryClient.invalidateQueries({ queryKey: LATEST_PICKS_KEY })
      void queryClient.invalidateQueries({ queryKey: PICKS_LIST_KEY })
    }
    was.current = state
  }, [status.data?.state, queryClient])
  return status
}
