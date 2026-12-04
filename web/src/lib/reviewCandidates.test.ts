import { afterEach, describe, expect, it } from 'vitest'
import {
  candidatesRequest,
  DEFAULT_REVIEW_CANDIDATES,
  storedReviewCandidates,
  storeReviewCandidates,
} from './reviewCandidates'

afterEach(() => localStorage.clear())

describe('review candidates', () => {
  it('sends nothing until turned on', () => {
    expect(candidatesRequest(DEFAULT_REVIEW_CANDIDATES, ['Technology'])).toBeNull()
  })

  it('sends a filter with every choice picked as no filter', () => {
    const request = candidatesRequest(
      {
        ...DEFAULT_REVIEW_CANDIDATES,
        on: true,
        kinds: 'stock',
        sectors: ['Energy', 'Technology'],
        sizes: ['mega', 'large', 'mid', 'small'],
        count: 10,
        added: ['NVDA'],
      },
      ['Energy', 'Technology'],
    )
    expect(request).toEqual({
      asset_types: ['stock'],
      sectors: [],
      sizes: [],
      count: 10,
      added_symbols: ['NVDA'],
      whole_screener: false,
      shortlist_size: 300,
    })
  })

  it('remembers the choices, dropping ones it does not know', () => {
    storeReviewCandidates({ ...DEFAULT_REVIEW_CANDIDATES, on: true, sizes: ['mid'], count: 40 })
    expect(storedReviewCandidates()).toMatchObject({ on: true, sizes: ['mid'], count: 40 })
    localStorage.setItem(
      'pyqxel.reviewCandidates',
      '{"on":true,"sizes":["huge"],"count":7,"wholeScreener":true,"shortlist":999}',
    )
    expect(storedReviewCandidates()).toMatchObject({
      on: true,
      sizes: [],
      count: 20,
      wholeScreener: true,
      shortlist: 300,
    })
  })
})
