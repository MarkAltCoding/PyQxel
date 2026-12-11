// The nightly refresh of the user's own screener: its query key, the time zones a refresh
// time can be in, and keeping the server's stored keys in step with the browser's.
import { enableNightlyRefresh } from '../api/endpoints'
import type {
  NightlyRefreshSettings,
  NightlyRefreshStatus,
  NightlySharing,
  NightlyTimeSlot,
} from '../api/types'

export const NIGHTLY_QUERY_KEY = ['nightly-refresh'] as const

/** The time zone a refresh time is in until the user picks another: New York's, US
 * Eastern Time, in which US markets keep their hours. */
export const DEFAULT_TIME_ZONE = 'America/New_York'

/** US time zones, listed first with their everyday names. */
export const US_TIME_ZONES: { value: string; label: string }[] = [
  { value: 'America/New_York', label: 'Eastern Time (New York)' },
  { value: 'America/Chicago', label: 'Central Time (Chicago)' },
  { value: 'America/Denver', label: 'Mountain Time (Denver)' },
  { value: 'America/Phoenix', label: 'Mountain Time, no daylight saving (Phoenix)' },
  { value: 'America/Los_Angeles', label: 'Pacific Time (Los Angeles)' },
  { value: 'America/Anchorage', label: 'Alaska Time (Anchorage)' },
  { value: 'Pacific/Honolulu', label: 'Hawaii Time (Honolulu)' },
]

/** Every other time zone the browser knows, by its IANA name, e.g. Europe/London; a short
 * list where the browser cannot list them. */
export function otherTimeZones(): string[] {
  const us = new Set(US_TIME_ZONES.map((zone) => zone.value))
  let all: string[]
  try {
    all = Intl.supportedValuesOf('timeZone')
  } catch {
    all = ['UTC', 'Europe/London', 'Europe/Paris', 'Asia/Tokyo', 'Australia/Sydney']
  }
  return all.filter((zone) => !us.has(zone))
}

/** `moment` as a date and time in `zone`, naming the zone, e.g. "Nov 3, 7:00 PM ET". A
 * US zone is named as the rest of the app names Eastern Time, without standard or
 * daylight: ET, CT, MT, PT. */
export function inTimeZone(moment: string, zone: string): string {
  try {
    return new Date(moment)
      .toLocaleString('en-US', {
        timeZone: zone,
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        timeZoneName: 'short',
      })
      .replace(/\b([ECMP])[SD]T$/, '$1T')
  } catch {
    return new Date(moment).toLocaleString('en-US')
  }
}

/** What a schedule's sharing of the server comes to, in a sentence or two: how many of
 * its runs in the days counted start with other users' refreshes, and how many on
 * average when they do, each of theirs counted only on the days it runs; and, when none
 * of its runs falls in it, the hour most others start in, in `zone`. */
export function sharingSummary(sharing: NightlySharing, zone: string): string {
  const runs = sharing.runs ?? []
  const days = sharing.days === 14 ? 'two weeks' : `${sharing.days} days`
  if (runs.length === 0) return `Your schedule has no refresh in the next ${days}.`
  const shared = runs.filter((run) => run.others > 0)
  const ofRuns =
    runs.length === 1 ? 'your one refresh' : `${shared.length} of your ${runs.length} refreshes`
  let first: string
  if (shared.length === 0) {
    first = `No other refresh starts with ${runs.length === 1 ? 'yours' : 'any of yours'} in the next ${days}, so ${runs.length === 1 ? 'it pays' : 'each pays'} for all of its server time.`
  } else {
    const average = shared.reduce((sum, run) => sum + run.others, 0) / shared.length
    const others = Number.isInteger(average) ? String(average) : average.toFixed(1)
    first = `In the next ${days}, other refreshes start with ${ofRuns} (${others} ${average === 1 ? 'other' : 'others'} on average when they do) and split the server’s time with ${shared.length === 1 ? 'it' : 'them'}.`
  }
  const busiest = sharing.busiest
  const hour = (moment: string) => new Date(moment).getUTCHours()
  const inBusiest = busiest && runs.some((run) => hour(run.checks_at) === hour(busiest.checks_at))
  return busiest && !inBusiest
    ? `${first} Most others start from ${slotSpan(busiest, zone)}.`
    : first
}

/** The span of refresh times one check starts, in `zone`, e.g. "6:08 to 7:07 PM": from
 * just after the check an hour before up to the check itself. */
export function slotSpan(slot: NightlyTimeSlot, zone: string): string {
  const clock = (moment: Date) =>
    moment.toLocaleTimeString('en-US', { timeZone: zone, hour: 'numeric', minute: '2-digit' })
  const end = new Date(slot.checks_at)
  const start = new Date(end.getTime() - 59 * 60_000)
  try {
    return `${clock(start)} to ${clock(end)}`
  } catch {
    return `${start.toISOString().slice(11, 16)} to ${end.toISOString().slice(11, 16)} UTC`
  }
}

/** A time zone's name for people: its everyday US name, or its IANA name with spaces. */
export function timeZoneLabel(zone: string): string {
  return US_TIME_ZONES.find((us) => us.value === zone)?.label ?? zone.replace(/_/g, ' ')
}

/** Sends the browser's current keys to the server again, if the user opted in, so the
 * stored copy matches them. Settings calls it after a key changes. */
export async function resyncNightlyKeys(
  status: NightlyRefreshStatus | undefined,
): Promise<NightlyRefreshStatus | undefined> {
  if (!status?.enabled || !status.refresh_time || !status.time_zone) return undefined
  return enableNightlyRefresh({
    refresh_time: status.refresh_time,
    time_zone: status.time_zone,
    // The same keys, limits, sets, and tickers the user chose, so a changed key does not
    // widen them.
    use_keys: status.providers ?? null,
    universes: status.universes ?? EVERYTHING,
    custom_symbols: status.custom_symbols ?? [],
    price_history_limits: status.price_history_limits ?? {},
  })
}

/** "As many as the key's plan allows", as the price-history controls hold it: more stocks
 * than are listed. Sent to the server as null. */
export const ALL_THE_PLAN_ALLOWS = 10_000

/** Price histories each key fetches a night until the user chooses, as the server's
 * default: about 90% of what its free plan answers, Tiingo's in an hour and the others'
 * in a day, less the refresh's other requests on the key. */
export const FREE_PLAN_HISTORIES: Record<PriceKey, number> = {
  tiingo: 44,
  fmp: 220,
  eodhd: 18,
  alpha_vantage: 19,
  finnhub: 0,
}

/** The usual choices for each key's nightly price histories, from what its plans allow:
 * the free plan's allowance, what a paid plan comfortably covers, and all its plan allows.
 * Custom takes any other number. */
export const PRICE_LIMIT_CHOICES: Record<PriceKey, { value: number; label: string }[]> = {
  tiingo: [
    { value: 44, label: '44 (free plan)' },
    { value: 1_000, label: '1,000 (paid plan)' },
    { value: ALL_THE_PLAN_ALLOWS, label: 'All the plan allows' },
  ],
  fmp: [
    { value: 220, label: '220 (free plan)' },
    { value: 3_000, label: '3,000 (paid plan)' },
    { value: ALL_THE_PLAN_ALLOWS, label: 'All the plan allows' },
  ],
  eodhd: [
    { value: 18, label: '18 (free plan)' },
    { value: 1_000, label: '1,000 (paid plan)' },
    { value: ALL_THE_PLAN_ALLOWS, label: 'All the plan allows' },
  ],
  alpha_vantage: [
    { value: 19, label: '19 (free plan)' },
    { value: 500, label: '500 (premium plan)' },
    { value: ALL_THE_PLAN_ALLOWS, label: 'All the plan allows' },
  ],
  finnhub: [
    { value: 0, label: 'None (free plan)' },
    { value: 1_000, label: '1,000 (paid plan)' },
    { value: ALL_THE_PLAN_ALLOWS, label: 'All the plan allows' },
  ],
}

/** A key's limit as the server stores it: null for all its plan allows. */
export function limitToServer(value: number): number | null {
  return value >= ALL_THE_PLAN_ALLOWS ? null : value
}

/** A key's limit as the controls hold it: the sentinel for all its plan allows. */
export function limitFromServer(value: number | null | undefined, key: PriceKey): number {
  if (value === undefined) return FREE_PLAN_HISTORIES[key]
  return value === null ? ALL_THE_PLAN_ALLOWS : value
}

/** The preview route's form of the limits: KEY:COUNT, or KEY:all. */
export function limitParams(limits: Partial<Record<PriceKey, number | null>>): string[] {
  return Object.entries(limits).map(([key, value]) => `${key}:${value === null ? 'all' : value}`)
}

/** Price-history keys, in the order a refresh tries them. Finnhub's candles need a paid
 * plan, so it is used only when chosen, last. */
export const PRICE_KEYS = ['tiingo', 'fmp', 'eodhd', 'alpha_vantage', 'finnhub'] as const

export type PriceKey = (typeof PRICE_KEYS)[number]

export type NightlyUniverse = NonNullable<NightlyRefreshSettings['universes']>[number]

/** Every US stock and ETF: what a refresh rebuilds until the user chooses. */
export const EVERYTHING: NightlyUniverse[] = ['us_stocks', 'us_etfs']

/** The sets a refresh can rebuild, combined as the user chooses. */
export const UNIVERSE_CHOICES: { value: NightlyUniverse; label: string }[] = [
  { value: 'us_stocks', label: 'Every US stock' },
  { value: 'us_etfs', label: 'Every US ETF' },
  { value: 'nasdaq', label: 'Stocks listed on Nasdaq' },
  { value: 'sp500', label: 'S&P 500' },
  { value: 'nasdaq100', label: 'Nasdaq-100' },
  { value: 'international', label: 'International stocks (US-listed)' },
]

/** Most tickers a user may add, as the server allows. */
export const MAX_CUSTOM_SYMBOLS = 100

/** The sets each set holds entirely: every US stock holds those listed on Nasdaq, the S&P
 * 500's and Nasdaq-100's companies, and foreign companies' US listings; Nasdaq holds the
 * Nasdaq-100. Ticking a set ticks these too. */
export const SET_HOLDS: Partial<Record<NightlyUniverse, NightlyUniverse[]>> = {
  us_stocks: ['nasdaq', 'sp500', 'nasdaq100', 'international'],
  nasdaq: ['nasdaq100'],
}

/** The set among `chosen` that holds `value` entirely, if one does. */
export function heldBy(value: NightlyUniverse, chosen: NightlyUniverse[]): NightlyUniverse | null {
  return chosen.find((set) => SET_HOLDS[set]?.includes(value)) ?? null
}

/** `moment` in the schedule's own `zone`, as `inTimeZone` writes it, with the Eastern
 * time the rest of the app uses after it when the zone is not Eastern:
 * "Dec 13, 7:00 PM CT (Dec 13, 8:00 PM ET)". */
export function inZoneAndEastern(moment: string, zone: string): string {
  const own = inTimeZone(moment, zone)
  const eastern = inTimeZone(moment, DEFAULT_TIME_ZONE)
  return own === eastern ? own : `${own} (${eastern})`
}
