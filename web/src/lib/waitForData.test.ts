import { describe, expect, it } from 'vitest'
import type { WaitPlan, WaitPlans } from '../api/types'
import {
  aboutTime,
  effectiveWait,
  offeredWaits,
  runTimeLine,
  WAIT_CHOICES,
  waitEstimate,
} from './waitForData'

function plan(wait: number, adds: boolean, complete: boolean, estimated: number | null): WaitPlan {
  return {
    wait_seconds: wait,
    minutes: 1,
    groups: [],
    articles: 0,
    headlines: 0,
    market_articles: 0,
    market_headlines: 0,
    calendar_days: 90,
    full_calendar_days: 90,
    complete,
    more: null,
    adds,
    estimated_seconds: estimated,
  }
}

// A report that needs one more minute of Finnhub's limit: waits past a minute add nothing.
const PLANS: WaitPlans = {
  per_minute: 55,
  choices: WAIT_CHOICES.map((choice) =>
    plan(choice.value, choice.value <= 60, choice.value >= 60, choice.value >= 60 ? 45 : 15),
  ),
}

describe('report waits', () => {
  it('offers only the waits that can gather more', () => {
    expect(offeredWaits(PLANS).map((choice) => choice.value)).toEqual([0, 60])
    expect(offeredWaits(undefined)).toEqual(WAIT_CHOICES)
  })

  it('uses the longest useful wait for a longer choice made elsewhere', () => {
    expect(effectiveWait(300, PLANS)).toBe(60)
    expect(effectiveWait(0, PLANS)).toBe(0)
    expect(effectiveWait(300, undefined)).toBe(300)
  })

  it('says how long each takes and whether anything is left out', () => {
    expect(waitEstimate(PLANS.choices[0])).toBe('about 15 seconds, some left out')
    expect(waitEstimate(PLANS.choices[1])).toBe('about 45 seconds, all of it')
    expect(waitEstimate(plan(0, true, true, null))).toBeNull()
    expect(aboutTime(150)).toBe('about 3 minutes')
  })
})

describe('the whole run', () => {
  const plans: WaitPlans = { ...PLANS, writing_seconds: 180, web_search_seconds: 60 }

  it('adds Claude’s writing after the data', () => {
    expect(runTimeLine(plans.choices[1], plans, { webSearch: false })).toBe(
      'In all, about 4 minutes in the app: about 45 seconds to gather data, then about 3 minutes for Claude to write.',
    )
  })

  it('counts the first pass and the web search, in the order they run', () => {
    expect(runTimeLine(plans.choices[1], plans, { webSearch: true, firstPassSeconds: 120 })).toBe(
      'In all, about 7 minutes in the app: about 2 minutes for the first pass, then about 45 seconds to gather data, then about 60 seconds to search the web, then about 3 minutes for Claude to write.',
    )
  })

  it('says nothing until the server has worked out the writing', () => {
    expect(runTimeLine(PLANS.choices[1], PLANS, { webSearch: false })).toBeNull()
  })
})
