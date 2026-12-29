// A list of picks made in the background: the nightly job makes it, so it may wait as long
// as gathering all the data takes, past the hour a run in the app may take.

import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getBackgroundPicks, getBackgroundRequest } from '../api/endpoints'
import type { BackgroundPicksStatus } from '../api/types'
import { LATEST_PICKS_KEY, PICKS_LIST_KEY } from './picks'
import { readStored, writeStored } from './storage'

export const BACKGROUND_PICKS_KEY = ['picks', 'background'] as const

/** How often the status is asked again while a list waits or runs. */
export const BACKGROUND_POLL_MS = 60_000

/** How long a finished or failed list's note stays on Your Picks. */
const SHOWN_AFTER_MS = 24 * 3600_000

/** Whether a list is waiting for the job or being made. */
export function backgroundGoing(status: BackgroundPicksStatus | undefined): boolean {
  return status?.state === 'waiting' || status?.state === 'running'
}

/** The run whose note on Your Picks has ended, kept with the account so it ends on every
 * device: its prompt was fetched, its list opened, or the note dismissed. */
const ENDED_KEY = 'pyqxel.backgroundPicksEnded'
/** The run a list was saved from, outside the app, after which its prompt is not offered
 * as ready any more. */
const USED_KEY = 'pyqxel.backgroundPromptUsed'

const heard = new Set<() => void>()
const listen = (listener: () => void) => {
  heard.add(listener)
  return () => heard.delete(listener)
}

/** What names one run: when it was asked for. */
const runOf = (status: BackgroundPicksStatus): string =>
  status.created_at ?? status.started_at ?? status.finished_at ?? ''

function mark(key: string, status: BackgroundPicksStatus | undefined | null): void {
  if (!status) return
  writeStored(key, runOf(status))
  heard.forEach((listener) => listener())
}

/** Ends the run's note on Your Picks. */
export const endBackgroundNote = (status: BackgroundPicksStatus | undefined | null) =>
  mark(ENDED_KEY, status)

/** Marks the run's prompt as used: a list was saved from it. */
export const markPromptUsed = (status: BackgroundPicksStatus | undefined | null) =>
  mark(USED_KEY, status)

/** Whether the mark kept under ``key`` names this run, kept in step across the page. */
function useMarked(key: string, status: BackgroundPicksStatus | undefined | null): boolean {
  const marked = useSyncExternalStore(listen, () => readStored(key))
  return Boolean(status) && marked === runOf(status!)
}

/** Whether the run's note on Your Picks has ended. */
export const useBackgroundNoteEnded = (status: BackgroundPicksStatus | undefined | null) =>
  useMarked(ENDED_KEY, status)

/** Whether a list was saved from the run's prompt. */
export const usePromptUsed = (status: BackgroundPicksStatus | undefined | null) =>
  useMarked(USED_KEY, status)

/** Whether Your Picks says where the latest list stands: while it waits or runs, and once it
 * ends until its note is ended (``ended``: its prompt fetched, its list opened, or the note
 * dismissed), or for a day at most, unless it was canceled. */
export function backgroundShown(
  status: BackgroundPicksStatus | undefined,
  now = new Date(),
  ended = false,
): boolean {
  if (!status) return false
  if (backgroundGoing(status)) return true
  if (ended || (status.state !== 'done' && status.state !== 'failed')) return false
  const finished = status.finished_at ? new Date(status.finished_at).getTime() : 0
  return now.getTime() - finished < SHOWN_AFTER_MS
}

/** When a running list should be done: its start plus the estimate, or null. */
export function expectedDone(status: BackgroundPicksStatus): Date | null {
  if (!status.started_at || status.estimated_seconds == null) return null
  return new Date(new Date(status.started_at).getTime() + status.estimated_seconds * 1000)
}

/** What the run was asked for, read once for each run, so a prompt built on one device is
 * described on every other. */
export function useBackgroundRequest(status: BackgroundPicksStatus | null) {
  return useQuery({
    queryKey: [...BACKGROUND_PICKS_KEY, 'request', status ? runOf(status) : null],
    queryFn: getBackgroundRequest,
    enabled: status !== null,
    staleTime: Infinity,
  })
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
