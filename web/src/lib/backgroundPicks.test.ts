import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { BackgroundPicksStatus } from '../api/types'
import {
  backgroundGoing,
  backgroundShown,
  endBackgroundNote,
  expectedDone,
  markPromptUsed,
  useBackgroundNoteEnded,
  usePromptUsed,
} from './backgroundPicks'

const NOW = new Date('2026-12-09T20:00:00Z')

function status(state: BackgroundPicksStatus['state'], extra = {}): BackgroundPicksStatus {
  return { available: true, state, ...extra }
}

describe('background picks', () => {
  it('shows a list while it waits or runs, and for a day after it ends', () => {
    expect(backgroundGoing(status('running'))).toBe(true)
    expect(backgroundShown(status('waiting'), NOW)).toBe(true)
    expect(backgroundShown(status('done', { finished_at: '2026-12-09T10:00:00Z' }), NOW)).toBe(true)
    expect(backgroundShown(status('failed', { finished_at: '2026-12-07T10:00:00Z' }), NOW)).toBe(
      false,
    )
    expect(backgroundShown(status('canceled'), NOW)).toBe(false)
    expect(backgroundShown(status('none'), NOW)).toBe(false)
  })

  it('ends a finished run’s note once ended, but never while it waits or runs', () => {
    const done = status('done', { finished_at: '2026-12-09T10:00:00Z' })
    expect(backgroundShown(done, NOW, true)).toBe(false)
    expect(backgroundShown(status('running'), NOW, true)).toBe(true)
  })

  it('remembers which run’s note ended and which prompt was used, for that run alone', () => {
    const first = status('done', { created_at: '2026-12-09T01:00:00Z', kind: 'prompt' })
    const next = status('done', { created_at: '2026-12-10T01:00:00Z', kind: 'prompt' })
    const ended = renderHook(({ run }) => useBackgroundNoteEnded(run), {
      initialProps: { run: first },
    })
    const used = renderHook(() => usePromptUsed(first))
    expect(ended.result.current).toBe(false)
    act(() => endBackgroundNote(first))
    expect(ended.result.current).toBe(true)
    ended.rerender({ run: next })
    expect(ended.result.current).toBe(false)
    expect(used.result.current).toBe(false)
    act(() => markPromptUsed(first))
    expect(used.result.current).toBe(true)
  })

  it('expects a running list done at its start plus the estimate', () => {
    const running = status('running', { started_at: NOW.toISOString(), estimated_seconds: 3600 })
    expect(expectedDone(running)?.toISOString()).toBe('2026-12-09T21:00:00.000Z')
    expect(expectedDone(status('waiting'))).toBeNull()
  })
})
