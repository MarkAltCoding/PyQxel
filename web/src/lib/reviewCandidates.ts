// The screener candidates a portfolio review may suggest buying: whether to give them,
// and how to narrow them, remembered for the account like the picks' profile.

import type { PortfolioAnalysisRequest } from '../api/types'
import { DEFAULT_SHORTLIST, SHORTLIST_CHOICES } from './picks'
import { readStored, writeStored } from './storage'

const KEY = 'pyqxel.reviewCandidates'

export type CandidateKinds = '' | 'stock' | 'etf'
export type CompanySize = 'mega' | 'large' | 'mid' | 'small'

export interface ReviewCandidatesForm {
  /** Whether the review is given candidates at all; off until turned on. */
  on: boolean
  kinds: CandidateKinds
  /** Sectors to keep; empty for every sector. */
  sectors: string[]
  /** Sizes to keep; empty for every size. */
  sizes: CompanySize[]
  count: number
  /** Tickers offered first, upper case. */
  added: string[]
  /** Whether a first pass reads every security that fits and shortlists the best. */
  wholeScreener: boolean
  /** How many the first pass shortlists. */
  shortlist: number
}

export const DEFAULT_REVIEW_CANDIDATES: ReviewCandidatesForm = {
  on: false,
  kinds: '',
  sectors: [],
  sizes: [],
  count: 20,
  added: [],
  wholeScreener: false,
  shortlist: DEFAULT_SHORTLIST,
}

export const SIZE_CHOICES: { value: CompanySize; label: string }[] = [
  { value: 'mega', label: 'Mega' },
  { value: 'large', label: 'Large' },
  { value: 'mid', label: 'Mid' },
  { value: 'small', label: 'Small' },
]

export const COUNT_CHOICES = [10, 20, 40] as const

const SIZES = new Set<string>(SIZE_CHOICES.map((choice) => choice.value))

export function storedReviewCandidates(): ReviewCandidatesForm {
  try {
    const kept = JSON.parse(readStored(KEY) ?? 'null') as Partial<ReviewCandidatesForm> | null
    if (!kept || typeof kept !== 'object') return DEFAULT_REVIEW_CANDIDATES
    const strings = (value: unknown) =>
      Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
    return {
      on: kept.on === true,
      kinds: kept.kinds === 'stock' || kept.kinds === 'etf' ? kept.kinds : '',
      sectors: strings(kept.sectors).slice(0, 20),
      sizes: strings(kept.sizes).filter((size): size is CompanySize => SIZES.has(size)),
      count: COUNT_CHOICES.includes(kept.count as (typeof COUNT_CHOICES)[number])
        ? (kept.count as number)
        : DEFAULT_REVIEW_CANDIDATES.count,
      added: strings(kept.added)
        .map((symbol) => symbol.toUpperCase())
        .slice(0, 25),
      wholeScreener: kept.wholeScreener === true,
      shortlist: SHORTLIST_CHOICES.includes(kept.shortlist as (typeof SHORTLIST_CHOICES)[number])
        ? (kept.shortlist as number)
        : DEFAULT_SHORTLIST,
    }
  } catch {
    return DEFAULT_REVIEW_CANDIDATES
  }
}

export function storeReviewCandidates(form: ReviewCandidatesForm): void {
  writeStored(KEY, JSON.stringify(form))
}

/** The request's `candidates`, or null when the review is to have none. A filter with
 * every choice picked is sent as no filter. */
export function candidatesRequest(
  form: ReviewCandidatesForm,
  allSectors: string[],
): PortfolioAnalysisRequest['candidates'] {
  if (!form.on) return null
  const everySector = allSectors.length > 0 && allSectors.every((s) => form.sectors.includes(s))
  return {
    asset_types: form.kinds ? [form.kinds] : [],
    sectors: everySector ? [] : form.sectors,
    sizes: form.sizes.length === SIZE_CHOICES.length ? [] : form.sizes,
    count: form.count,
    added_symbols: form.added,
    whole_screener: form.wholeScreener,
    shortlist_size: form.shortlist,
  }
}
