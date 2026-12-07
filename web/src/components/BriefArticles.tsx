import { InfoTip } from './InfoTip'

/** The choice of brief write-ups of the articles read for picks or a review. */
export function BriefArticlesOption({
  checked,
  onChange,
  disabled = false,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
}) {
  return (
    <div className="filter-row" style={{ alignItems: 'center' }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={checked}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
          />
          <span>Brief article summaries</span>
        </label>
        <InfoTip topic="briefArticles" />
      </span>
    </div>
  )
}
