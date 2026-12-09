import { describe, expect, it } from 'vitest'
import type { BackgroundPicksStatus } from '../api/types'
import { backgroundGoing, backgroundShown, expectedDone } from './backgroundPicks'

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

  it('expects a running list done at its start plus the estimate', () => {
    const running = status('running', { started_at: NOW.toISOString(), estimated_seconds: 3600 })
    expect(expectedDone(running)?.toISOString()).toBe('2026-12-09T21:00:00.000Z')
    expect(expectedDone(status('waiting'))).toBeNull()
  })
})
