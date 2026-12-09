// The market calendar as rows a day, for the Markets page.
import type { MarketCalendar, MarketStatus } from '../api/types'
import { clockTime, compact, marketDay, money } from './format'

const HOURS: Record<string, string> = {
  bmo: 'before the open',
  amc: 'after the close',
  dmh: 'during market hours',
}

export interface CalendarRow {
  date: string
  kind: 'fomc' | 'earnings' | 'ipo' | 'holiday'
  title: string
  detail?: string
  symbol?: string
  /** Orders rows within a day: FOMC first, then larger companies and IPOs. */
  rank: number
}

/** Finnhub's "09:30-13:00" as "Trading 9:30 AM to 1:00 PM ET". */
function tradingHours(hours: string): string {
  const match = /^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$/.exec(hours.trim())
  if (!match) return `Trading ${hours} ET`
  const clock = (hour: string, minute: string) => {
    const h = Number(hour)
    return `${h % 12 || 12}:${minute} ${h < 12 ? 'AM' : 'PM'}`
  }
  return `Trading ${clock(match[1]!, match[2]!)} to ${clock(match[3]!, match[4]!)} ET`
}

/** Every event of the calendar as one row a day, in date order. */
export function calendarRows(calendar: MarketCalendar): CalendarRow[] {
  const rows: CalendarRow[] = []
  for (const meeting of calendar.fomc) {
    if (meeting.start !== meeting.end && meeting.start >= calendar.start) {
      rows.push({ date: meeting.start, kind: 'fomc', title: 'Fed meeting begins', rank: 1e15 })
    }
    rows.push({
      date: meeting.end,
      kind: 'fomc',
      title: 'Fed rate decision',
      detail: `Statement at 2:00 PM ET${meeting.projections ? ', with economic projections' : ''}`,
      rank: 1e16,
    })
  }
  for (const event of calendar.earnings) {
    const estimates = [
      (event.hour && HOURS[event.hour]) || 'time not announced',
      event.eps_estimate != null ? `EPS est. ${money(event.eps_estimate)}` : undefined,
      event.revenue_estimate != null
        ? `revenue est. ${compact(event.revenue_estimate)}`
        : undefined,
    ].filter(Boolean)
    rows.push({
      date: event.date,
      kind: 'earnings',
      symbol: event.symbol,
      title: event.name ? `${event.name} (${event.symbol})` : event.symbol,
      detail: estimates.join(' · ') || undefined,
      rank: event.market_cap ?? (event.revenue_estimate ?? 0) * 20,
    })
  }
  for (const ipo of calendar.ipos) {
    const parts = [
      ipo.status,
      ipo.exchange,
      ipo.shares != null ? `${compact(ipo.shares, '')} shares` : undefined,
      ipo.price ? `at $${ipo.price}` : undefined,
      ipo.value ? `${compact(ipo.value)} raised` : undefined,
    ].filter(Boolean)
    rows.push({
      date: ipo.date,
      kind: 'ipo',
      symbol: ipo.symbol ?? undefined,
      title: ipo.symbol ? `${ipo.name} (${ipo.symbol})` : ipo.name,
      detail: parts.join(' · ') || undefined,
      rank: ipo.value ?? 0,
    })
  }
  for (const holiday of calendar.holidays) {
    rows.push({
      date: holiday.date,
      kind: 'holiday',
      title: holiday.trading_hours
        ? `${holiday.name}: early close`
        : `${holiday.name}: markets closed`,
      detail: holiday.trading_hours ? tradingHours(holiday.trading_hours) : undefined,
      rank: 1e14,
    })
  }
  return rows.sort((a, b) => a.date.localeCompare(b.date) || b.rank - a.rank)
}

/** The day of `moment` as "today", "tomorrow", or "Mon, Dec 28", in Eastern Time. */
function dayWord(moment: string, now: Date): string {
  const day = marketDay(moment)
  const today = marketDay(now)
  const tomorrow = marketDay(new Date(new Date(`${today}T12:00:00Z`).getTime() + 86_400_000))
  if (day === today) return 'today'
  if (day === tomorrow) return 'tomorrow'
  return new Date(`${day}T12:00:00Z`).toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  })
}

/** Whether US markets are open, in a line: "US markets open, regular hours, close at
 * 4:00 PM ET", or when closed, when they next open. */
export function marketStatusText(status: MarketStatus, now: Date = new Date()): string {
  const opens = status.next_open
    ? `, open ${dayWord(status.next_open, now)} at ${clockTime(status.next_open)}`
    : ''
  if (status.is_open && status.session && status.session !== 'regular') {
    return `US markets open, ${status.session} session${opens.replace(', open', ', regular hours open')}`
  }
  if (status.is_open) {
    return `US markets open, regular hours${status.closes_at ? `, close at ${clockTime(status.closes_at)}` : ''}`
  }
  const holiday = status.holiday ? ` for ${status.holiday}` : ''
  if (status.session === 'pre-market')
    return `US markets in pre-market trading${opens.replace(', open', ', regular hours open')}`
  if (status.session === 'post-market')
    return `US markets closed, after-hours trading until 8:00 PM ET${opens}`
  return `US markets closed${holiday}${opens}`
}
