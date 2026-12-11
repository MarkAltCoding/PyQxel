import { describe, expect, it } from 'vitest'
import { inZoneAndEastern, sharingSummary, slotSpan } from './nightlyRefresh'

// Checks at 7 past each UTC hour; in November, New York is five hours behind UTC.
const slots = [
  { checks_at: '2026-11-12T00:07:00Z', others: 2 },
  { checks_at: '2026-11-12T01:07:00Z', others: 1 },
  { checks_at: '2026-11-12T02:07:00Z', others: 0 },
]

describe('sharingSummary', () => {
  const run = (checks_at: string, others: number) => ({ checks_at, others })

  it('counts the runs others share and their average, on the days they run', () => {
    const sharing = {
      days: 14,
      runs: [
        run('2026-12-12T00:07:00Z', 2),
        run('2026-12-13T00:07:00Z', 0),
        run('2026-12-15T00:07:00Z', 1),
      ],
      busiest: slots[0],
    }
    expect(sharingSummary(sharing, 'America/New_York')).toBe(
      'In the next two weeks, other refreshes start with 2 of your 3 refreshes (1.5 others on average when they do) and split the server’s time with them.',
    )
  })

  it('names the busiest hour only when none of the runs falls in it', () => {
    const sharing = { days: 14, runs: [run('2026-12-12T02:07:00Z', 0)], busiest: slots[0] }
    expect(sharingSummary(sharing, 'America/New_York')).toBe(
      'No other refresh starts with yours in the next two weeks, so it pays for all of its server time. Most others start from 6:08 PM to 7:07 PM.',
    )
  })

  it('says when the schedule has no run in the days counted', () => {
    expect(sharingSummary({ days: 14, runs: [], busiest: null }, 'America/New_York')).toBe(
      'Your schedule has no refresh in the next two weeks.',
    )
  })
})

describe('slotSpan', () => {
  it('names the times a check starts, in the zone', () => {
    expect(slotSpan(slots[0]!, 'America/New_York')).toBe('6:08 PM to 7:07 PM')
  })
})

describe('inZoneAndEastern', () => {
  const moment = '2026-12-14T01:00:00Z' // Dec 13, 8:00 PM in New York.

  it('shows an Eastern schedule once, as ET', () => {
    expect(inZoneAndEastern(moment, 'America/New_York')).toBe('Dec 13, 8:00 PM ET')
  })

  it('adds the Eastern time after another zone’s', () => {
    expect(inZoneAndEastern(moment, 'America/Chicago')).toBe(
      'Dec 13, 7:00 PM CT (Dec 13, 8:00 PM ET)',
    )
    expect(inZoneAndEastern(moment, 'Asia/Tokyo')).toMatch(
      /^Dec 14, 10:00 AM GMT\+9 \(Dec 13, 8:00 PM ET\)$/,
    )
  })
})
