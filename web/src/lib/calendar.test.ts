import { describe, expect, it } from 'vitest'
import type { MarketCalendar } from '../api/types'
import { calendarRows, marketStatusText } from './calendar'

const CALENDAR: MarketCalendar = {
  start: '2026-10-25',
  end: '2026-11-23',
  fomc: [{ start: '2026-10-27', end: '2026-10-28', projections: false }],
  earnings: [
    { symbol: 'SMALL', date: '2026-10-28', market_cap: 2e10 },
    { symbol: 'AAPL', name: 'Apple Inc.', date: '2026-10-28', hour: 'amc', market_cap: 3e12 },
  ],
  ipos: [{ date: '2026-10-26', name: 'Big Co', symbol: 'BIG', status: 'expected' }],
  holidays: [{ date: '2026-11-26', name: 'Thanksgiving Day', trading_hours: null }],
  status: null,
  notice: null,
}

describe('calendarRows', () => {
  it('orders days, and within a day the Fed first, then larger companies', () => {
    const rows = calendarRows(CALENDAR)
    expect(rows.map((row) => [row.date, row.kind, row.symbol ?? null])).toEqual([
      ['2026-10-26', 'ipo', 'BIG'],
      ['2026-10-27', 'fomc', null],
      ['2026-10-28', 'fomc', null],
      ['2026-10-28', 'earnings', 'AAPL'],
      ['2026-10-28', 'earnings', 'SMALL'],
      ['2026-11-26', 'holiday', null],
    ])
    expect(rows[2]?.title).toBe('Fed rate decision')
    expect(rows[3]?.title).toBe('Apple Inc. (AAPL)')
    expect(rows[3]?.detail).toBe('after the close')
    expect(rows[4]?.detail).toBe('time not announced')
    expect(rows[5]?.title).toBe('Thanksgiving Day: markets closed')
  })

  it('writes an early close in clock time and EPS estimates in dollars', () => {
    const rows = calendarRows({
      ...CALENDAR,
      fomc: [],
      ipos: [],
      earnings: [
        { symbol: 'MU', date: '2026-12-17', hour: 'amc', eps_estimate: 39.3915, market_cap: 1e11 },
      ],
      holidays: [{ date: '2026-11-27', name: 'Black Friday', trading_hours: '09:30-13:00' }],
    })
    expect(rows[0]?.detail).toBe('Trading 9:30 AM to 1:00 PM ET')
    expect(rows[1]?.detail).toBe('after the close · EPS est. $39.39')
  })
})

describe('marketStatusText', () => {
  const now = new Date('2026-12-09T16:00:00Z')
  const base = { as_of: now.toISOString(), session: null, holiday: null }

  it('says when an open market closes', () => {
    expect(
      marketStatusText(
        { ...base, is_open: true, session: 'regular', closes_at: '2026-12-09T21:00:00Z' },
        now,
      ),
    ).toBe('US markets open, regular hours, close at 4:00 PM ET')
  })

  it('names a session outside regular hours', () => {
    expect(
      marketStatusText(
        { ...base, is_open: true, session: 'overnight', next_open: '2026-12-09T14:30:00Z' },
        new Date('2026-12-09T03:00:00Z'),
      ),
    ).toBe('US markets open, overnight session, regular hours open tomorrow at 9:30 AM ET')
  })

  it('says when a closed market next opens', () => {
    expect(
      marketStatusText(
        { ...base, is_open: false, holiday: 'Christmas Day', next_open: '2026-12-10T14:30:00Z' },
        now,
      ),
    ).toBe('US markets closed for Christmas Day, open tomorrow at 9:30 AM ET')
    expect(
      marketStatusText({ ...base, is_open: false, next_open: '2026-12-14T14:30:00Z' }, now),
    ).toBe('US markets closed, open Mon, Dec 14 at 9:30 AM ET')
  })
})
