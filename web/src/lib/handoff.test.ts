import { describe, expect, it } from 'vitest'
import { handoffBlock, hasHandoff, HANDOFF_END, withHandoff, withoutHandoff } from './handoff'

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
