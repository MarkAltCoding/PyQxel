import { useQuery } from '@tanstack/react-query'
import { estimateFirstPass } from '../api/endpoints'
import type { PicksRequest } from '../api/types'
import { money } from '../lib/format'
import { modelName } from '../lib/modelName'
import { SHORTLIST_CHOICES } from '../lib/picks'
import { aboutTime } from '../lib/waitForData'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { Segmented } from './Segmented'

/**
 * "Weigh the whole screener": a cheaper model first reads every eligible security's
 * figures and names a shortlist, which the main pass weighs with full data. Before the
 * person starts, it says what that reads, costs on their key, and takes, from the stored
 * screener alone.
 */
export function WholeScreenerOption({
  checked,
  onChange,
  shortlist,
  onShortlist,
  request,
  disabled = false,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  shortlist: number
  onShortlist: (size: number) => void
  /** What the next picks would be asked for, the whole screener on. */
  request: PicksRequest
  disabled?: boolean
}) {
  const planned: PicksRequest = {
    profile: { horizon: request.profile?.horizon, asset_types: request.profile?.asset_types },
    added_symbols: request.added_symbols,
    holdings_portfolios: request.holdings_portfolios,
    whole_screener: true,
    shortlist_size: shortlist,
  }
  const estimate = useQuery({
    queryKey: ['first-pass-estimate', planned],
    queryFn: () => estimateFirstPass(planned),
    enabled: checked,
    staleTime: 5 * 60_000,
  })
  const found = estimate.data
  return (
    <div className="stack" style={{ gap: 6, marginTop: 8 }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={checked}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
          />
          Weigh the whole screener
        </label>
        <InfoTip topic="picksWholeScreener" />
      </span>
      {checked && (
        <>
          <div className="field">
            <span className="heading-with-info">
              First pass’s shortlist
              <InfoTip topic="picksShortlist" />
            </span>
            <Segmented
              label="First pass’s shortlist"
              value={String(shortlist)}
              options={SHORTLIST_CHOICES.map((size) => ({
                value: String(size),
                label: `${size} securities`,
              }))}
              onChange={(next) => onShortlist(Number(next))}
            />
          </div>
          {estimate.error !== null && <ErrorNotice error={estimate.error} />}
          {estimate.isLoading && <span className="muted">Working out the size and cost…</span>}
          {found && !found.needed && (
            <Notice>
              Every one of the screener’s {found.eligible.toLocaleString()} eligible securities is
              already among the candidates, so no first pass is needed: Claude weighs them all.
            </Notice>
          )}
          {found?.needed && (
            <Notice>
              <strong>First pass:</strong> {modelName(found.first_pass_model)} reads{' '}
              {found.eligible.toLocaleString()} of the screener’s{' '}
              {found.securities.toLocaleString()} securities (those that could be picked) in{' '}
              {found.parts} {found.parts === 1 ? 'part' : 'parts'}, about{' '}
              {found.first_pass_tokens.toLocaleString()} tokens: about{' '}
              {money(found.first_pass_cost)} on your Anthropic key and{' '}
              {aboutTime(found.first_pass_seconds)}, before the wait below.{' '}
              <strong>Main pass:</strong> its shortlist adds up to{' '}
              {found.main_pass_added_candidates.toLocaleString()} candidates to{' '}
              {modelName(found.main_pass_model)}’s prompt, about{' '}
              {found.main_pass_added_tokens.toLocaleString()} tokens more, about{' '}
              {money(found.main_pass_added_cost)}, and longer waits gather news for up to 250
              stocks. Using Claude outside the app below costs nothing extra on your plan.
            </Notice>
          )}
        </>
      )}
    </div>
  )
}
