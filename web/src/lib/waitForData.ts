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
  { value: 120, label: 'Up to 2 minutes' },
  { value: 300, label: 'Up to 5 minutes' },
  { value: 600, label: 'Up to 10 minutes' },
  { value: 900, label: 'Up to 15 minutes' },
  { value: 1200, label: 'Up to 20 minutes' },
  { value: 1800, label: 'Up to 30 minutes' },
  { value: 2700, label: 'Up to 45 minutes' },
  { value: 3600, label: 'Up to 1 hour' },
]

/** Longest a run in the app may take: the server's request limit. A run whose wait would
 * not leave Claude time to write within it waits less, and its notice says what that left
 * out; a prompt taken outside the app may wait the whole time. */
export const IN_APP_SECONDS = 3600

/** Five minutes unless the person chose otherwise: enough for a full picks list or a
 * review of 40 holdings on a free Finnhub plan. */
export const DEFAULT_WAIT_SECONDS = 300

export function useWaitChoice(): [number, (seconds: number) => void] {
  const [seconds, setSeconds] = useState(() => {
    const stored = Number(readStored(KEY))
    return WAIT_CHOICES.some((choice) => choice.value === stored) && readStored(KEY) !== null
      ? stored
      : DEFAULT_WAIT_SECONDS
  })
  return [
    seconds,
    (next) => {
      writeStored(KEY, String(next))
      setSeconds(next)
    },
  ]
}

/** The waits worth offering for a request: every one when the server has not said, else
 * only those that gather more than a shorter wait. */
export function offeredWaits(plans?: WaitPlans): { value: number; label: string }[] {
  if (!plans?.choices) return WAIT_CHOICES
  // A plan that does not say counts as adding something.
  const adds = new Set(
    plans.choices.filter((plan) => plan.adds !== false).map((plan) => plan.wait_seconds),
  )
  const offered = WAIT_CHOICES.filter((choice) => adds.has(choice.value))
  return offered.length ? offered : WAIT_CHOICES
}

/** The wait to use for `seconds` chosen elsewhere: itself when offered, else the longest
 * offered wait under it (a longer one would gather nothing more), else the shortest. */
export function effectiveWait(seconds: number, plans?: WaitPlans): number {
  const offered = offeredWaits(plans).map((choice) => choice.value)
  if (offered.includes(seconds)) return seconds
  const under = offered.filter((value) => value <= seconds)
  return under.length ? Math.max(...under) : Math.min(...offered)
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

/** A wait's name in the list: how long gathering takes for this request and whether it
 * gets everything, where the server worked that out, else the longest it may wait. */
export function waitLabel(choice: { value: number; label: string }, plan?: WaitPlan): string {
  if (!plan || plan.estimated_seconds == null) return choice.label
  const time = aboutTime(plan.estimated_seconds)
  return `${time.charAt(0).toUpperCase()}${time.slice(1)}, ${plan.complete ? 'everything' : 'some data left out'}`
}

/** What the app's whole run takes besides the wait itself: Claude's first pass over the
 * whole screener when chosen, and the web search when on. */
export interface RunExtras {
  webSearch: boolean
  /** The first pass's estimate, when the whole screener is weighed; 0 otherwise. */
  firstPassSeconds?: number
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
  const line = `In all, ${aboutTime(found.total)} in the app: ${found.stages.join(', then ')}.`
  if (found.total <= IN_APP_SECONDS) return line
  return `${line} A run in the app stops at an hour, so it waits only as long as leaves Claude time to write; use Claude outside the app to wait the whole time.`
}
