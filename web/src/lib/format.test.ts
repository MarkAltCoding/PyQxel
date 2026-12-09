import { describe, expect, it } from 'vitest'
import {
  clipped,
  compact,
  dateTime,
  dayOpen,
  exchangeName,
  industryName,
  listed,
  marketDay,
  money,
  percent,
  shortDate,
  signedPercent,
  spanWords,
  timeAgo,
  tone,
} from './format'

describe('format', () => {
  it('shows decimals as percentages, grouped', () => {
    expect(percent(0.253)).toBe('25.3%')
    expect(percent(11.685)).toBe('1,168.5%')
    expect(signedPercent(0.048)).toBe('+4.8%')
    expect(signedPercent(-0.2)).toBe('-20.0%')
  })

  it('shows a dash for missing values', () => {
    expect(percent(null)).toBe('—')
    expect(money(undefined)).toBe('—')
    expect(compact(Number.NaN)).toBe('—')
  })

  it('abbreviates large amounts', () => {
    expect(compact(4.9e12)).toBe('$4.9T')
    expect(compact(883.5e9)).toBe('$883.5B')
    expect(compact(12_000_000, '')).toBe('12.0M')
  })

  it('marks gains and losses', () => {
    expect(tone(0.1)).toBe('up')
    expect(tone(-0.1)).toBe('down')
    expect(tone(0)).toBeUndefined()
  })

  it('shows a value that rounds to zero as zero, without a sign or a color', () => {
    expect(signedPercent(-0.00001)).toBe('0.0%')
    expect(signedPercent(0.00001)).toBe('0.0%')
    expect(percent(-0.0004)).toBe('0.0%')
    expect(signedPercent(-0.0005)).toBe('-0.1%')
    expect(signedPercent(-0.00001, 3)).toBe('-0.001%')
    expect(tone(-0.00001)).toBeUndefined()
    expect(tone(0.00049)).toBeUndefined()
    expect(tone(-0.0005)).toBe('down')
    expect(tone(-0.00001, 3)).toBe('down')
  })

  it('labels a point measured at the open', () => {
    expect(dayOpen('2026-12-07')).toBe('Dec 7 open')
  })

  it('says how long ago a time was, then the date beyond a week', () => {
    const now = new Date('2026-10-22T15:00:00Z')
    expect(timeAgo('2026-10-22T14:59:40Z', now)).toBe('just now')
    expect(timeAgo('2026-10-22T14:59:00Z', now)).toBe('1 minute ago')
    expect(timeAgo('2026-10-22T12:00:00Z', now)).toBe('3 hours ago')
    expect(timeAgo('2026-10-20T15:00:00Z', now)).toBe('2 days ago')
    expect(timeAgo('2026-10-01T15:00:00Z', now)).toBe('Oct 1')
    expect(timeAgo(null, now)).toBe('—')
  })
})

describe('listed', () => {
  it('writes lists with the serial comma', () => {
    expect(listed(['A'])).toBe('A')
    expect(listed(['A', 'B'])).toBe('A and B')
    expect(listed(['A', 'B', 'C'])).toBe('A, B, and C')
    expect(listed(['A', 'B', 'C'], 'or')).toBe('A, B, or C')
  })
})

describe('times in Eastern Time', () => {
  it('dates a story from 8 p.m. in New York on its New York day, whatever the device', () => {
    // 01:00 UTC on Nov 24 is 8:00 p.m. on Nov 23 in New York.
    expect(dateTime('2026-11-24T01:00:00Z')).toBe('Nov 23, 2026, 8:00 PM ET')
    expect(shortDate('2026-11-24T01:00:00Z')).toBe('Nov 23, 2026')
    expect(marketDay('2026-11-24T01:00:00Z')).toBe('2026-11-23')
    expect(shortDate('2026-11-24')).toBe('Nov 24, 2026')
  })
})

describe('exchangeName', () => {
  it('names an exchange as investors know it, whatever code a provider used', () => {
    expect(exchangeName('NMS')).toBe('Nasdaq')
    expect(exchangeName('PCX')).toBe('NYSE Arca')
    expect(exchangeName('NYSE ARCA')).toBe('NYSE Arca')
    expect(exchangeName('XETRA')).toBe('XETRA')
    expect(exchangeName(null)).toBeNull()
  })
})

describe('small values and long text', () => {
  it('shows a value that rounds to nothing as $0, never -$0', () => {
    expect(money(-0.004)).toBe('$0.00')
    expect(money(-0.42, 'USD', 0)).toBe('$0')
    expect(money(-0.6, 'USD', 0)).toBe('-$1')
  })

  it('cuts long text at a word, with an ellipsis', () => {
    expect(clipped('short', 10)).toBe('short')
    expect(clipped('moderate risk · “keep AAPL and add some bonds”', 30)).toBe(
      'moderate risk · “keep AAPL…',
    )
  })

  it('names a window in months or years', () => {
    expect(spanWords('2025-12-09T00:00:00Z', '2026-12-08T00:00:00Z')).toBe('1 year')
    expect(spanWords('2021-12-09T00:00:00Z', '2026-12-08T00:00:00Z')).toBe('5 years')
    expect(spanWords('2026-06-09T00:00:00Z', '2026-12-08T00:00:00Z')).toBe('6 months')
  })
})

describe('industryName', () => {
  it('writes an SEC industry in plain words and leaves others alone', () => {
    expect(industryName('Services-Computer Programming, Data Processing, Etc.')).toBe(
      'Computer programming and data processing services',
    )
    expect(industryName('Internet Content & Information')).toBe('Internet Content & Information')
  })
})
