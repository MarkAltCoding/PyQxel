// How long the person will wait for more data where a provider's per-minute limit holds it
// back, remembered for this account: the same choice is offered for stock reports,
// portfolio reviews, and Claude's Picks, and goes into the prompt taken outside the app too.
// A free Finnhub plan answers 60 requests a minute, so the news, analysts' ratings, and
// calendar of many stocks take several minutes; the report's notice says what more waiting
// would have added.

import { useState } from 'react'
import type { WaitPlan, WaitPlans } from '../api/types'
import { readStored, writeStored } from './storage'

const KEY = 'pyqxel.waitForData'

export const WAIT_CHOICES: { value: number; label: string }[] = [
  { value: 0, label: 'No waiting' },
  { value: 60, label: 'Up to 1 minute' },
  { value: 300, label: 'Up to 5 minutes' },
  { value: 900, label: 'Up to 15 minutes' },
  { value: 1800, label: 'Up to 30 minutes' },
  { value: 3600, label: 'Up to 1 hour' },
]

/** The choice of waiting as long as gathering all the data takes, stored in place of a
 * number of seconds; the server's plan says how long that is for each request. */
export const ALL_DATA = -1

/** Waits offered by earlier versions, still honored when one is stored. */
const OLDER_WAITS = [120, 600, 1200, 2700]

/** Longest a run in the app may take: the server's request limit. A run whose wait would
 * not leave Claude time to write within it waits less, and its notice says what that left
 * out; a prompt taken outside the app may wait the whole time. */
export const IN_APP_SECONDS = 3600

/** Five minutes unless the person chose otherwise: enough for a full picks list or a
 * review of 40 holdings on a free Finnhub plan. */
export const DEFAULT_WAIT_SECONDS = 300

export function useWaitChoice(): [number, (seconds: number) => void] {
  const [seconds, setSeconds] = useState(() => {
    const kept = readStored(KEY)
    const stored = Number(kept)
    const known =
      stored === ALL_DATA ||
      OLDER_WAITS.includes(stored) ||
      WAIT_CHOICES.some((choice) => choice.value === stored)
    return kept !== null && known ? stored : DEFAULT_WAIT_SECONDS
  })
  return [
    seconds,
    (next) => {
      writeStored(KEY, String(next))
      setSeconds(next)
    },
  ]
}

/** The plan that gathers everything, when the server found one that fits: within the
 * app's hour, or longer where the run may go to the background. */
export function fullPlan(plans: WaitPlans | undefined, background = false): WaitPlan | null {
  const full = plans?.full
  if (!full) return null
  return background || full.wait_seconds <= IN_APP_SECONDS ? full : null
}

/** The waits worth offering for a request: every one when the server has not said, else
 * only those that gather more than a shorter wait and less than everything (all of it is
 * its own choice, "All data"). */
export function offeredWaits(
  plans?: WaitPlans,
  background = false,
): { value: number; label: string }[] {
  if (!plans?.choices) return WAIT_CHOICES
  const full = fullPlan(plans, background)
  // A plan that does not say counts as adding something.
  const adds = new Set(
    plans.choices
      .filter((plan) => plan.adds !== false && !(full && plan.wait_seconds >= full.wait_seconds))
      .map((plan) => plan.wait_seconds),
  )
  const offered = WAIT_CHOICES.filter((choice) => adds.has(choice.value))
  return offered.length || full ? offered : WAIT_CHOICES
}

/** The choice to show for `seconds` chosen elsewhere: "All data" when it gathers
 * everything, itself when offered, else the longest offered wait under it (a longer one
 * would gather nothing more), else the shortest. */
export function shownWait(seconds: number, plans?: WaitPlans, background = false): number {
  const full = fullPlan(plans, background)
  if (full && (seconds === ALL_DATA || seconds >= full.wait_seconds)) return ALL_DATA
  const offered = offeredWaits(plans, background).map((choice) => choice.value)
  if (!offered.length) return ALL_DATA
  if (seconds === ALL_DATA) return Math.max(...offered)
  if (offered.includes(seconds)) return seconds
  const under = offered.filter((value) => value <= seconds)
  return under.length ? Math.max(...under) : Math.min(...offered)
}

/** The seconds to send for `seconds` chosen: the wait that gathers everything for "All
 * data", else the choice shown for it. */
export function effectiveWait(seconds: number, plans?: WaitPlans, background = false): number {
  const shown = shownWait(seconds, plans, background)
  if (shown !== ALL_DATA) return shown
  return fullPlan(plans, background)?.wait_seconds ?? IN_APP_SECONDS
}

/** The plan of the choice shown, for its estimates. */
export function planOf(shown: number, plans?: WaitPlans, background = false): WaitPlan | undefined {
  if (shown === ALL_DATA) return fullPlan(plans, background) ?? undefined
  return plans?.choices?.find((plan) => plan.wait_seconds === shown)
}

/** "about 45 seconds" or "about 2 minutes". */
export function aboutTime(seconds: number): string {
  if (seconds < 90) return `about ${Math.max(5, Math.round(seconds / 5) * 5)} seconds`
  return `about ${Math.round(seconds / 60)} minutes`
}

/** What a wait's choice says beside its name, when the server worked it out: how long the
 * data takes, and whether anything is left out. */
export function waitEstimate(plan: WaitPlan | undefined): string | null {
  if (!plan || plan.estimated_seconds == null) return null
  return `${aboutTime(plan.estimated_seconds)}, ${plan.complete ? 'all of it' : 'some left out'}`
}

/** What a wait leaves out, the biggest gap first: "news for 12 of 30 stocks". */
export function leftOut(plan: WaitPlan): string {
  const stocks = plan.groups.reduce((sum, group) => sum + group.stocks, 0)
  const news = plan.groups.reduce((sum, group) => sum + group.with_news, 0)
  const signals = plan.groups.reduce((sum, group) => sum + group.with_signals, 0)
  if (news < stocks) return `news for ${news} of ${stocks} stocks`
  if (signals < stocks) return `ratings and earnings for ${signals} of ${stocks} stocks`
  if (plan.calendar_days < plan.full_calendar_days)
    return `${plan.calendar_days} of ${plan.full_calendar_days} days of earnings calendar`
  return 'some data left out'
}

/** A wait's name in the list: how long gathering takes for this request and what it
 * leaves out, where the server worked that out, else the longest it may wait. */
export function waitLabel(choice: { value: number; label: string }, plan?: WaitPlan): string {
  if (!plan || plan.estimated_seconds == null) return choice.label
  const time = aboutTime(plan.estimated_seconds)
  return `${time.charAt(0).toUpperCase()}${time.slice(1)}, ${plan.complete ? 'everything' : leftOut(plan)}`
}

/** The "All data" choice's name: how long gathering everything takes, and whether the run
 * goes to the background for it. */
export function allDataLabel(plan: WaitPlan | null, inBackground: boolean): string {
  if (!plan || plan.estimated_seconds == null) return 'All data'
  const time = longTime(plan.estimated_seconds)
  return inBackground ? `All data, in the background (${time})` : `All data (${time})`
}

/** "about 45 minutes" or "about 2.5 hours". */
export function longTime(seconds: number): string {
  if (seconds < 5400) return aboutTime(seconds)
  return `about ${Math.round(seconds / 1800) / 2} hours`
}

/** What the app's whole run takes besides the wait itself: Claude's first pass over the
 * whole screener when chosen, and the web search when on. */
export interface RunExtras {
  webSearch: boolean
  /** The first pass's estimate, when the whole screener is weighed; 0 otherwise. */
  firstPassSeconds?: number
  /** Whether a run past the app's hour goes to the background (Claude's Picks). */
  background?: boolean
}

/** The whole run's time in the app, stage by stage, where the server worked it out: the
 * first pass, gathering the data, the web search, and Claude's writing, one after another.
 * Null until the gathering and the writing are both known. */
export function runTime(
  plan: WaitPlan | undefined,
  plans: WaitPlans | undefined,
  extras: RunExtras,
): { total: number; stages: string[] } | null {
  const gather = plan?.estimated_seconds
  const writing = plans?.writing_seconds
  if (gather == null || writing == null) return null
  const parts: [number, string][] = []
  if (extras.firstPassSeconds) parts.push([extras.firstPassSeconds, 'for the first pass'])
  parts.push([gather, 'to gather data'])
  if (extras.webSearch && plans?.web_search_seconds)
    parts.push([plans.web_search_seconds, 'to search the web'])
  parts.push([writing, 'for Claude to write'])
  return {
    total: parts.reduce((sum, [seconds]) => sum + seconds, 0),
    stages: parts.map(([seconds, what]) => `${aboutTime(seconds)} ${what}`),
  }
}

/** "In all, about 6 minutes in the app: about 3 minutes to gather data, then about 3
 * minutes for Claude to write." Null until the server has worked it out. */
export function runTimeLine(
  plan: WaitPlan | undefined,
  plans: WaitPlans | undefined,
  extras: RunExtras,
): string | null {
  const found = runTime(plan, plans, extras)
  if (!found) return null
  // The stages run one after another, so they are told in order.
  const line = `In all, ${longTime(found.total)} in the app: ${found.stages.join(', then ')}.`
  if (found.total <= IN_APP_SECONDS) return line
  if (extras.background)
    return `In all, ${longTime(found.total)}, longer than a run in the app may take, so it runs in the background: ${found.stages.join(', then ')}.`
  return `${line} A run in the app stops at an hour, so it waits only as long as leaves Claude time to write; use Claude outside the app to wait the whole time.`
}
