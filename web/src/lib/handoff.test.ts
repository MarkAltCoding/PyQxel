import { describe, expect, it } from 'vitest'
import type { PicksCheck, PicksScorecard } from '../api/types'
// The server's tests read the same fixture (tests/test_scheduled_handoff.py), so the
// handoffs the app and scheduled picks write agree.
import fixture from './handoff_checks.fixture.json'
import {
  CHECKS_HEADING,
  HANDOFF_END,
  ORDERS_HEADING,
  SCORECARD_LAST_LINE,
  checksText,
  gapNote,
  handoffBlock,
  handoffWithOrders,
  hasHandoff,
  scorecardText,
  withHandoff,
  withoutHandoff,
} from './handoff'

const MADE = '2026-12-06T15:00:00Z'
const NOTE = 'Keep ACME while it holds $90.'

describe('the handoff block', () => {
  it('is labeled with the list’s date and a closing marker', () => {
    const block = handoffBlock(`  ${NOTE}\n`, MADE)
    expect(block).toBe(
      `From Claude’s Picks of Dec 6, 2026: its handoff for this list\n${NOTE}\n${HANDOFF_END}`,
    )
  })

  it('is added after other context, which stays as it was', () => {
    const block = handoffBlock(NOTE, MADE)
    const context = withHandoff('A research note.\n', block)
    expect(context).toBe(`A research note.\n\n${block}`)
    expect(hasHandoff(context, block)).toBe(true)
    expect(withHandoff('', block)).toBe(block)
  })

  it('replaces an older handoff block only', () => {
    const older = handoffBlock('Keep OLD.', '2026-11-29T15:00:00Z')
    const block = handoffBlock(NOTE, MADE)
    const context = `Before.\n\n${older}\n\nAfter.`
    expect(withHandoff(context, block)).toBe(`Before.\n\n${block}\n\nAfter.`)
  })

  it('is taken back out without touching the rest', () => {
    const block = handoffBlock(NOTE, MADE)
    expect(withoutHandoff(`Before.\n\n${block}\n\nAfter.`)).toBe('Before.\n\nAfter.')
    expect(withoutHandoff(`Before.\n\n${block}`)).toBe('Before.')
    expect(withoutHandoff(block)).toBe('')
    expect(withoutHandoff('Nothing labeled.')).toBe('Nothing labeled.')
  })

  it('is no longer this list’s once edited or cleared', () => {
    const block = handoffBlock(NOTE, MADE)
    expect(hasHandoff(block.replace('ACME', 'ACM'), block)).toBe(false)
    expect(hasHandoff('', block)).toBe(false)
  })
})

describe('the orders in a handoff', () => {
  it('follow the note, and stand alone when there is no note', () => {
    const orders = '- ACME, limit $101.50: Bought Dec 7 at $101.20.'
    expect(handoffWithOrders('Keep ACME.', orders)).toBe(
      `Keep ACME.\n\n${ORDERS_HEADING}\n${orders}`,
    )
    expect(handoffWithOrders(null, orders)).toBe(`${ORDERS_HEADING}\n${orders}`)
    expect(handoffWithOrders('Keep ACME.', null)).toBe('Keep ACME.')
    expect(handoffWithOrders(' ', '')).toBeNull()
  })
})

// The same cases as tests/test_scheduled_handoff.py, so both write the same line.
const GAP =
  'PyQxel’s note: this list was for one week, and about one more week went by with no list after it. Go by the portfolio for what is held now, and weigh what changed since.'

describe('the line on periods with no list', () => {
  const made = '2026-12-14T15:00:00Z'
  const at = (day: string) => new Date(`${day}T17:00:00Z`)

  it('is written only once a list is much older than its period', () => {
    expect(gapNote(made, 1, at('2026-12-21'))).toBeNull()
    expect(gapNote(made, 1, at('2026-12-24'))).toBeNull()
    expect(gapNote(made, 1, at('2026-12-27'))).toBe(GAP)
    expect(gapNote(made, 1, at('2027-01-04'))).toContain('about 2 more weeks went by')
    expect(gapNote(made, 4, at('2027-01-13'))).toBeNull()
    expect(gapNote(made, 4, at('2027-02-08'))).toContain('was for 4 weeks, and about 4 more weeks')
    expect(gapNote(made, 0.2, at('2026-12-27'))).toBeNull()
  })

  it('leaves the handoff known as the same one as more periods pass', () => {
    const later = gapNote(made, 1, at('2027-01-04'))
    const before = handoffBlock(NOTE, made)
    const context = withHandoff('Mine.', handoffBlock(`${GAP}\n\n${NOTE}`, made))
    expect(hasHandoff(context, handoffBlock(`${later}\n\n${NOTE}`, made))).toBe(true)
    expect(hasHandoff(`Mine.\n\n${before}`, handoffBlock(`${GAP}\n\n${NOTE}`, made))).toBe(true)
    expect(hasHandoff(context, handoffBlock('Another note.', made))).toBe(false)
  })
})

describe('scorecardText', () => {
  it('writes the scorecard as the server does', () => {
    const text = scorecardText(fixture.scorecard as PicksScorecard)
    expect(text).toBe(fixture.scorecard_text)
    expect(text?.endsWith(SCORECARD_LAST_LINE)).toBe(true)
    expect(scorecardText({ lists: 0 } as PicksScorecard)).toBeNull()
    expect(handoffWithOrders('Watch BIG.', '- BIG filled.', null, text)).toBe(
      `Watch BIG.\n\n${ORDERS_HEADING}\n- BIG filled.\n\n${text}`,
    )
    expect(scorecardText({ lists: 1, excess: -0.01 } as PicksScorecard)).toBe(
      'PyQxel’s scorecard of this routine’s last 1 list whose periods are over, measured by the app:\n- Against the S&P 500: -1.0 points a list on average.\n' +
        SCORECARD_LAST_LINE,
    )
  })
})

describe('checksText', () => {
  it('writes the checks as the server does', () => {
    expect(checksText(fixture.checks as unknown as PicksCheck[])).toBe(fixture.text)
    expect(fixture.text.startsWith(CHECKS_HEADING)).toBe(true)
    expect(checksText([])).toBeNull()
    expect(handoffWithOrders('Watch BIG.', null, fixture.text)).toBe(
      `Watch BIG.\n\n${fixture.text}`,
    )
  })
})
