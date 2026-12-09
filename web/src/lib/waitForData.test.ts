import { describe, expect, it } from 'vitest'
import type { WaitPlan, WaitPlans } from '../api/types'
import {
  aboutTime,
  ALL_DATA,
  allDataLabel,
  leftOut,
  shownWait,
  waitLabel,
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

describe('all data', () => {
  // Waits past five minutes add nothing for these picks, and the wait that gathers it all is
  // two hours: offered only where the run may go to the background.
  const groups = [
    {
      name: 'Likeliest picks',
      stocks: 30,
      with_news: 12,
      with_signals: 30,
      articles_each: 1,
      headlines_each: 5,
    },
  ]
  const short = { ...plan(300, true, false, 280), groups }
  const full = {
    ...plan(7200, true, true, 7000),
    groups: groups.map((group) => ({ ...group, with_news: 30 })),
  }
  const plans: WaitPlans = {
    per_minute: 60,
    choices: [
      plan(0, true, false, 20),
      plan(60, true, false, 70),
      short,
      plan(900, true, false, 880),
    ],
    full,
    writing_seconds: 300,
  }

  it('says what a shorter wait leaves out', () => {
    expect(leftOut(short)).toBe('news for 12 of 30 stocks')
    expect(waitLabel({ value: 300, label: '' }, short)).toBe(
      'About 5 minutes, news for 12 of 30 stocks',
    )
  })

  it('sends the wait that gathers everything, in the background only past the hour', () => {
    expect(shownWait(ALL_DATA, plans, true)).toBe(ALL_DATA)
    expect(effectiveWait(ALL_DATA, plans, true)).toBe(7200)
    expect(offeredWaits(plans, true).map((choice) => choice.value)).toEqual([0, 60, 300, 900])
    // In the app, the longest wait stands in for it.
    expect(effectiveWait(ALL_DATA, plans)).toBe(900)
    expect(allDataLabel(full, true)).toBe('All data, in the background (about 2 hours)')
  })

  it('shows a longer stored wait as all data once it gathers everything', () => {
    const quick: WaitPlans = { ...plans, full: { ...full, wait_seconds: 900 } }
    expect(shownWait(1800, quick)).toBe(ALL_DATA)
    expect(offeredWaits(quick).map((choice) => choice.value)).toEqual([0, 60, 300])
  })
})
