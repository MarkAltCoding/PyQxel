import { describe, expect, it } from 'vitest'
import { summaryBlocks } from './checkSummary'

describe('summaryBlocks', () => {
  it('draws the overview, then each list under its heading', () => {
    expect(
      summaryBlocks(
        'Down a little.\nMain developments:\n- BIG beat.\n- CHEAP cut.\nWhat to watch:\n- BIG’s earnings',
      ),
    ).toEqual([
      { kind: 'text', text: 'Down a little.' },
      { kind: 'list', heading: 'Main developments:', items: ['BIG beat.', 'CHEAP cut.'] },
      { kind: 'list', heading: 'What to watch:', items: ['BIG’s earnings'] },
    ])
  })

  it('draws an older summary’s list run inside a sentence as a list', () => {
    expect(
      summaryBlocks(
        'Keep all twelve. Before Friday, watch these: - the index buying of Cheniere - what Coca-Cola’s filing says - the slide in SAIC',
      ),
    ).toEqual([
      { kind: 'text', text: 'Keep all twelve. Before Friday, watch these:' },
      {
        kind: 'list',
        heading: null,
        items: [
          'the index buying of Cheniere',
          'what Coca-Cola’s filing says',
          'the slide in SAIC',
        ],
      },
    ])
  })

  it('leaves a plain summary, and a lone dash, as text', () => {
    expect(summaryBlocks('Most of the list holds up - for now.')).toEqual([
      { kind: 'text', text: 'Most of the list holds up - for now.' },
    ])
    expect(summaryBlocks('Note: one - two.')).toEqual([{ kind: 'text', text: 'Note: one - two.' }])
    expect(summaryBlocks(null)).toEqual([])
  })
})
