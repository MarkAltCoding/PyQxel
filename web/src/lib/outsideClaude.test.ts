import { describe, expect, it } from 'vitest'
import { PICKS_OPENING, READ_WHOLE_ASK, firstPassOpening, staleWeekNotice } from './outsideClaude'

// A prompt made from Friday, December 4, 2026's data plans a week from Monday the 7th's
// open (9:30 a.m. ET, 14:30 UTC) to Friday the 11th's close.
const UNTIL = '2026-12-11T21:00:00Z'

describe('staleWeekNotice', () => {
  it('says nothing while the period is still ahead', () => {
    expect(staleWeekNotice('2026-12-04', '1 week', UNTIL, new Date('2026-12-05T15:00:00Z'))).toBe(
      null,
    )
    expect(staleWeekNotice('2026-12-04', '1 week', UNTIL, new Date('2026-12-07T14:29:00Z'))).toBe(
      null,
    )
  })

  it('warns once the period has begun, and once it has ended', () => {
    const begun = staleWeekNotice('2026-12-04', '1 week', UNTIL, new Date('2026-12-07T14:30:00Z'))
    expect(begun).toMatch(/data is from Dec 4.*the 1 week it plans is already under way/)
    expect(begun).toMatch(/get a fresh prompt/)
    const ended = staleWeekNotice('2026-12-04', '1 week', UNTIL, new Date('2026-12-12T15:00:00Z'))
    expect(ended).toMatch(/the 1 week it plans has already ended/)
  })

  it('counts a weekday’s prompt from the next day’s open', () => {
    // Made from Tuesday's data, the period begins at Wednesday's open.
    expect(staleWeekNotice('2026-12-08', '1 month', null, new Date('2026-12-08T22:00:00Z'))).toBe(
      null,
    )
    expect(
      staleWeekNotice('2026-12-08', '1 month', null, new Date('2026-12-09T15:00:00Z')),
    ).toMatch(/is already under way/)
  })

  it('says nothing about a prompt whose day of data is missing', () => {
    expect(staleWeekNotice('', '1 week', null)).toBe(null)
  })
})

describe('PICKS_OPENING', () => {
  it('says who made the prompt and that the decisions are the person’s', () => {
    expect(PICKS_OPENING).toMatch(/^I made this prompt with PyQxel, an investment research app/)
    expect(PICKS_OPENING).toMatch(/aren’t financial advice and the decisions are mine/)
  })
})

describe('firstPassOpening', () => {
  it('says the part only shortlists for a second pass, and names the part', () => {
    const message = firstPassOpening(2, 4)
    expect(message).toMatch(/^I made this prompt with PyQxel, an investment research app I use\./)
    expect(message).toMatch(/part 2 of 4 of the first pass, the first of two steps/)
    expect(message).toMatch(/only shortlists candidates for a second pass/)
    expect(message).toMatch(/not a list of trades/)
    expect(message).toMatch(/isn’t financial advice and the decisions are mine/)
    expect(message).toMatch(/Please follow the file’s instructions\.$/)
  })

  it('names no part when there is one, and asks a long one to be read whole', () => {
    expect(firstPassOpening(1, 1)).toMatch(/It is the first pass, the first of two steps/)
    expect(firstPassOpening(1, 1, true).endsWith(READ_WHOLE_ASK)).toBe(true)
    expect(firstPassOpening(1, 1)).not.toContain(READ_WHOLE_ASK)
  })
})
