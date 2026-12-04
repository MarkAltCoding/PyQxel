import { useQuery } from '@tanstack/react-query'
import { getUniverseStatus } from '../api/endpoints'
import type { FirstPassEstimate } from '../api/types'
import {
  COUNT_CHOICES,
  SIZE_CHOICES,
  type CandidateKinds,
  type CompanySize,
  type ReviewCandidatesForm,
} from '../lib/reviewCandidates'
import { InfoTip } from './InfoTip'
import { MultiToggle } from './MultiToggle'
import { PicksCandidates } from './PicksCandidates'
import { Segmented } from './Segmented'
import { WholeScreenerOption } from './WholeScreenerOption'

const KINDS: { value: CandidateKinds; label: string }[] = [
  { value: '', label: 'Stocks and ETFs' },
  { value: 'stock', label: 'Stocks' },
  { value: 'etf', label: 'ETFs' },
]

const COUNTS = COUNT_CHOICES.map((count) => ({ value: String(count), label: String(count) }))

/** Whether a review is given securities from the screener to suggest buying, and how to
 * narrow them: kind, sector, size, how many, and tickers to offer first. */
export function ReviewCandidatesField({
  form,
  onChange,
  estimate,
  estimateKey,
  disabled = false,
}: {
  form: ReviewCandidatesForm
  onChange: (next: ReviewCandidatesForm) => void
  /** What weighing the whole screener would read and cost for this review. */
  estimate: () => Promise<FirstPassEstimate>
  estimateKey: unknown
  disabled?: boolean
}) {
  const status = useQuery({
    queryKey: ['universe-status'],
    queryFn: getUniverseStatus,
    enabled: form.on,
  })
  const sectors = status.data?.sectors ?? []
  const change = (next: Partial<ReviewCandidatesForm>) => onChange({ ...form, ...next })
  return (
    <div className="stack review-candidates" style={{ gap: 8, marginBottom: 12 }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={form.on}
            disabled={disabled}
            onChange={(event) => change({ on: event.target.checked })}
          />
          Suggest buys from the screener
        </label>
        <InfoTip topic="reviewCandidates" />
      </span>
      {form.on && (
        <>
          <div className="filter-row" style={{ alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <div className="field">
              <span>Kinds</span>
              <Segmented
                label="Kinds of candidate"
                value={form.kinds}
                options={KINDS}
                onChange={(kinds) => change({ kinds })}
              />
            </div>
            {form.kinds !== 'etf' && (
              <div className="field">
                <span className="heading-with-info">
                  Company size
                  <InfoTip topic="candidateSize" />
                </span>
                <MultiToggle
                  label="Company size"
                  values={form.sizes.length ? form.sizes : SIZE_CHOICES.map((c) => c.value)}
                  options={SIZE_CHOICES}
                  onChange={(sizes) => change({ sizes: sizes as CompanySize[] })}
                />
              </div>
            )}
            <div className="field">
              <span>How many</span>
              <Segmented
                label="How many candidates"
                value={String(form.count)}
                options={COUNTS}
                onChange={(count) => change({ count: Number(count) })}
              />
            </div>
          </div>
          {form.kinds !== 'etf' && sectors.length > 0 && (
            <div className="field">
              <span>Sectors</span>
              <MultiToggle
                label="Sectors"
                values={form.sectors.length ? form.sectors : sectors}
                options={sectors.map((sector) => ({ value: sector, label: sector }))}
                onChange={(next) => change({ sectors: next })}
              />
            </div>
          )}
          <PicksCandidates
            added={form.added}
            onChange={(added) => change({ added })}
            request={() => ({ profile: { asset_types: form.kinds ? [form.kinds] : [] } })}
            disabled={disabled}
            showList={false}
          />
          <WholeScreenerOption
            checked={form.wholeScreener}
            onChange={(wholeScreener) => change({ wholeScreener })}
            shortlist={form.shortlist}
            onShortlist={(shortlist) => change({ shortlist })}
            estimate={estimate}
            estimateKey={estimateKey}
            disabled={disabled}
          />
        </>
      )}
    </div>
  )
}
