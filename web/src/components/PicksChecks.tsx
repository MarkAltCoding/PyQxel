import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { deleteCheck, dismissCheck, getCheckKeys, setAutomaticChecks } from '../api/endpoints'
import type {
  CheckAdvice,
  CheckBuy,
  CheckFlag,
  CheckKeys,
  PicksCheck,
  PicksChecks,
} from '../api/types'
import {
  checkBuyOrder,
  checksKey,
  CHECK_KEYS_KEY,
  deleteNote,
  FLAG_LABELS,
  firstCheckNote,
  keysWhere,
  laterClaudeChecks,
  unseenFlags,
  usePicksChecks,
} from '../lib/checks'
import { summaryBlocks } from '../lib/checkSummary'
import { percent, shortDate } from '../lib/format'
import { modelName } from '../lib/modelName'
import { PICKS_LIST_KEY } from '../lib/picks'
import { providerKeys } from '../lib/providerKeys'
import { safeUrl } from '../lib/safeUrl'
import { ConfirmDialog } from './ConfirmDialog'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'

/** What the market data keys a check runs on allow, in a short sentence. */
function keysNote(keys: CheckKeys | undefined, available: boolean | undefined): string | null {
  if (!keys) return null
  if (keys.stored)
    return keys.prices
      ? `They run on the keys stored for ${keysWhere(keys.source)}.`
      : `They run on the keys stored for ${keysWhere(keys.source)}, none of which gives daily prices, so they read events alone.`
  if (available === false) return 'This server cannot store keys, so they read SEC filings alone.'
  return 'Making the list stores your market data keys on PyQxel’s server, encrypted (never your Anthropic key), until no list has checks on.'
}

/** The form's choice of automatic checks for the list about to be made. */
export function AutomaticChecksOption({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean
  onChange: (on: boolean) => void
  disabled?: boolean
}) {
  const status = useQuery({ queryKey: CHECK_KEYS_KEY, queryFn: getCheckKeys, enabled: checked })
  const note = checked ? keysNote(status.data?.keys, status.data?.available) : null
  return (
    <div className="stack" style={{ gap: 4 }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={checked}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
          />
          Check these picks each evening (automatic checks)
        </label>
        <InfoTip topic="automaticChecks" />
      </span>
      {note && (
        <p className="disclaimer" style={{ margin: 0 }}>
          {note}
        </p>
      )}
    </div>
  )
}

/** Whether this browser sends a market data key that could be stored for the checks. */
function hasMarketKey(): boolean {
  const keys = providerKeys()
  return Boolean(keys.tiingo || keys.fmp || keys.eodhd || keys.alpha_vantage || keys.finnhub)
}

/** The run's "Automatic checks" switch, kept small beside its title. Turning it on with no
 * keys stored asks first whether to store this browser's market data keys. */
export function AutomaticChecksSwitch({ id }: { id: string }) {
  const queryClient = useQueryClient()
  const checks = usePicksChecks(id)
  const [asking, setAsking] = useState(false)
  const save = useMutation({
    mutationFn: ({ on, store }: { on: boolean; store: boolean }) =>
      setAutomaticChecks(id, on, store),
    onSuccess: (data: PicksChecks) => {
      queryClient.setQueryData(checksKey(id), data)
      void queryClient.invalidateQueries({ queryKey: CHECK_KEYS_KEY })
      setAsking(false)
    },
  })
  const data = checks.data
  if (!data) return null
  const turn = (on: boolean) => {
    if (on && !data.keys.stored && data.available && hasMarketKey()) setAsking(true)
    else save.mutate({ on, store: false })
  }
  return (
    <div className="stack" style={{ gap: 2 }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={data.automatic}
            disabled={save.isPending || (!data.running && !data.automatic)}
            onChange={(event) => turn(event.target.checked)}
          />
          Automatic checks
        </label>
        <InfoTip topic="automaticChecks" />
      </span>
      {/* Off needs no words: the box says so. */}
      {(!data.running || data.automatic) && (
        <span className="disclaimer" style={{ margin: 0 }}>
          {!data.running
            ? 'The holding period is over.'
            : data.checked_through
              ? `Checked through ${shortDate(data.checked_through)}`
              : firstCheckNote()}
        </span>
      )}
      {save.error !== null && <ErrorNotice error={save.error} />}
      {asking && (
        <ConfirmDialog
          title="Store your market data keys?"
          confirmLabel="Store them and turn on"
          busy={save.isPending}
          onConfirm={() => save.mutate({ on: true, store: true })}
          onCancel={() => setAsking(false)}
        >
          <p>
            Checks run each evening with your browser closed, so they need your market data keys on
            PyQxel’s server, encrypted. Your Anthropic key is never stored for them, and the keys
            are deleted once no list has checks on.
          </p>
          <button
            type="button"
            className="button ghost small"
            disabled={save.isPending}
            onClick={() => save.mutate({ on: true, store: false })}
          >
            Turn on without them (SEC filings only)
          </button>
        </ConfirmDialog>
      )}
    </div>
  )
}

/** One short notice on the run for the newest automatic check that flagged something and
 * has not been dismissed. */
export function ChecksNotice({
  id,
  onOpen,
  onCheck,
}: {
  id: string
  onOpen: () => void
  /** Opens the "Run a check" options, which the notice suggests. */
  onCheck?: () => void
}) {
  const queryClient = useQueryClient()
  const checks = usePicksChecks(id)
  const flagged = unseenFlags(checks.data)
  const dismiss = useMutation({
    mutationFn: (check: PicksCheck) => dismissCheck(id, check.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: checksKey(id) }),
  })
  if (!flagged) return null
  return (
    <Notice tone="warning">
      <div className="stack" style={{ gap: 6 }}>
        <span>
          <strong>Checked {shortDate(flagged.market_day)}:</strong> {flagged.summary}
        </span>
        <div className="filter-row">
          <button type="button" className="button small" onClick={onOpen}>
            See the checks
          </button>
          {onCheck && checks.data?.running && (
            <button type="button" className="button ghost small" onClick={onCheck}>
              Run a Claude check
            </button>
          )}
          <button
            type="button"
            className="button ghost small"
            disabled={dismiss.isPending}
            onClick={() => dismiss.mutate(flagged)}
          >
            Dismiss
          </button>
        </div>
      </div>
    </Notice>
  )
}

function FlagLine({ flag }: { flag: CheckFlag }) {
  // A news provider's link, shown only when it is a web page (never javascript: or data:).
  const href = safeUrl(flag.url)
  return (
    <li className="check-flag">
      <span
        className={`badge${flag.kind === 'stop_loss' || flag.serious ? ' critical' : flag.kind === 'take_profit' ? ' good' : ''}`}
      >
        {FLAG_LABELS[flag.kind]}
      </span>{' '}
      <strong>{flag.symbol}</strong>{' '}
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {flag.title}
        </a>
      ) : (
        flag.title
      )}
      {flag.detail && <span className="muted"> · {flag.detail}</span>}
      {flag.serious && (
        <>
          {' · '}
          <strong>Ask Claude to check this holding now.</strong> <InfoTip topic="seriousFiling" />
        </>
      )}
    </li>
  )
}

const ACTION_LABELS: Record<CheckAdvice['action'], string> = {
  keep: 'Keep',
  trim: 'Trim',
  sell: 'Sell',
}

/** One holding's advice: the action and where the money goes, the reason on click. */
function AdviceLine({ advice, reinvested }: { advice: CheckAdvice; reinvested: boolean }) {
  const tone = advice.action === 'sell' ? ' critical' : advice.action === 'trim' ? ' warning' : ''
  const goes = reinvested ? 'the buys below' : 'cash'
  const money =
    advice.action === 'keep'
      ? null
      : advice.action === 'trim' && advice.target_weight != null
        ? `to ${percent(advice.target_weight, 0)} at the next open; the rest to ${goes}`
        : `at the next open; the money to ${goes}`
  return (
    <li className="check-advice">
      <details>
        <summary>
          <span className={`badge${tone}`}>{ACTION_LABELS[advice.action]}</span>{' '}
          <strong>{advice.symbol}</strong>
          {money && <span className="muted"> {money}</span>}
        </summary>
        <p style={{ margin: '4px 0 0' }}>{advice.reason}</p>
      </details>
    </li>
  )
}

/** A buy the check suggests with the money freed: what, how much, and its order, the
 * reason on click. */
function BuyLine({ buy }: { buy: CheckBuy }) {
  return (
    <li className="check-advice">
      <details>
        <summary>
          <span className="badge good">{buy.kind === 'add_to_pick' ? 'Add' : 'Buy'}</span>{' '}
          <strong>{buy.symbol}</strong>
          <span className="muted"> {percent(buy.weight, 0)} of the money</span>
        </summary>
        <p className="muted" style={{ margin: '4px 0 0' }}>
          {checkBuyOrder(buy.order)}
        </p>
        <p style={{ margin: '4px 0 0' }}>{buy.reason}</p>
      </details>
    </li>
  )
}

function CheckCard({ check, onDelete }: { check: PicksCheck; onDelete: () => void }) {
  const buys = check.buys ?? []
  const sells = (check.advice ?? []).some((advice) => advice.action !== 'keep')
  return (
    <li className="check-card">
      <div className="check-card-head">
        <strong>{shortDate(check.market_day)}</strong>
        <span className="badge">
          {check.kind === 'automatic' ? 'Automatic · no AI' : 'Claude check'}
        </span>
        {check.kind === 'claude' && check.model && (
          <span className="muted">{modelName(check.model, check.effort)}</span>
        )}
        <button
          type="button"
          className="button ghost small danger check-card-delete"
          aria-label={`Delete the check of ${shortDate(check.market_day)}`}
          onClick={onDelete}
        >
          Delete
        </button>
      </div>
      <CheckSummary text={check.summary} />
      {(check.flags ?? []).length > 0 && (
        <ul className="check-flags" aria-label={`Flags of ${shortDate(check.market_day)}`}>
          {(check.flags ?? []).map((flag) => (
            <FlagLine key={flag.key} flag={flag} />
          ))}
        </ul>
      )}
      {(check.advice ?? []).length > 0 && (
        <>
          <span className="heading-with-info">
            <span className="muted">Advice</span>
            <InfoTip topic="checkAdvice" />
          </span>
          <ul className="check-advice-list" aria-label={`Advice of ${shortDate(check.market_day)}`}>
            {(check.advice ?? []).map((advice) => (
              <AdviceLine key={advice.symbol} advice={advice} reinvested={buys.length > 0} />
            ))}
          </ul>
        </>
      )}
      {buys.length > 0 && (
        <>
          <span className="heading-with-info">
            <span className="muted">Where the money goes</span>
            <InfoTip topic="checkBuys" />
          </span>
          <ul className="check-advice-list" aria-label={`Buys of ${shortDate(check.market_day)}`}>
            {buys.map((buy) => (
              <BuyLine key={buy.symbol} buy={buy} />
            ))}
          </ul>
        </>
      )}
      {check.next_picks_note && (
        <>
          <span className="heading-with-info">
            <span className="muted">For your next picks</span>
            <InfoTip topic="checkNextPicksNote" />
          </span>
          <p className="check-next-note">{check.next_picks_note}</p>
        </>
      )}
      {check.kind === 'claude' && sells && buys.length === 0 && (
        <p className="disclaimer" style={{ margin: '6px 0 0' }}>
          The money freed is held as cash.
        </p>
      )}
      {check.notice && (
        <p className="disclaimer" style={{ margin: '6px 0 0' }}>
          {check.notice}
        </p>
      )}
    </li>
  )
}

/** The run's checks, newest first: each one's day, its kind, and what it flagged. */
export function SavedChecks({ id }: { id: string }) {
  const queryClient = useQueryClient()
  const checks = usePicksChecks(id)
  const data = checks.data
  const [doomed, setDoomed] = useState<PicksCheck | null>(null)
  const remove = useMutation({
    mutationFn: (check: PicksCheck) => deleteCheck(id, check.id),
    onSuccess: (left: PicksChecks) => {
      queryClient.setQueryData(checksKey(id), left)
      // What was adjusted by the checks deleted is measured again from the ones left.
      void queryClient.invalidateQueries({ queryKey: ['picks', 'performance', id] })
      void queryClient.invalidateQueries({ queryKey: [...PICKS_LIST_KEY, 'performance'] })
      void queryClient.invalidateQueries({ queryKey: ['picks', 'record'] })
      setDoomed(null)
    },
  })
  const later = doomed ? laterClaudeChecks(doomed, data?.checks ?? []).length : 0
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="heading-with-info">
        <h3 style={{ margin: 0 }}>Saved Checks</h3>
        <InfoTip topic="savedChecks" />
      </div>
      {checks.error !== null && <ErrorNotice error={checks.error} />}
      {data?.last_notice && <Notice>{data.last_notice}</Notice>}
      {data && (data.checks ?? []).length === 0 && (
        <p className="muted" style={{ margin: 0 }}>
          {data.automatic
            ? 'No checks kept yet: one is kept on each evening something is flagged.'
            : 'No checks yet. Turn on automatic checks above, or run a Claude check.'}
        </p>
      )}
      {data && (data.checks ?? []).length > 0 && (
        <ol className="check-list">
          {(data.checks ?? []).map((check) => (
            <CheckCard key={check.id} check={check} onDelete={() => setDoomed(check)} />
          ))}
        </ol>
      )}
      {doomed && (
        <ConfirmDialog
          title={`Delete the ${doomed.kind === 'claude' ? 'Claude' : 'automatic'} check of ${shortDate(doomed.market_day)}?`}
          confirmLabel={later > 0 ? `Delete ${later + 1} checks` : 'Delete it'}
          busy={remove.isPending}
          onConfirm={() => remove.mutate(doomed)}
          onCancel={() => {
            remove.reset()
            setDoomed(null)
          }}
        >
          <p>
            {doomed.kind === 'claude'
              ? deleteNote(later)
              : 'Its flags go with it. Automatic checks give no advice, so nothing else changes.'}
          </p>
          {doomed.kind === 'claude' && (
            <p className="muted">
              The performance with checks, the state the next check starts from, and the handoff
              then follow the checks left. Automatic checks are kept.
            </p>
          )}
          {remove.error !== null && <ErrorNotice error={remove.error} />}
        </ConfirmDialog>
      )}
    </div>
  )
}

/** A check's summary: its overview, then its main developments and what to watch as
 * lists (`lib/checkSummary.ts`). */
function CheckSummary({ text }: { text: string | null | undefined }) {
  const blocks = summaryBlocks(text)
  if (!blocks.length) return null
  return (
    <div className="check-summary">
      {blocks.map((block, index) =>
        block.kind === 'text' ? (
          <p key={index}>{block.text}</p>
        ) : (
          <div key={index}>
            {block.heading && (
              <p className="check-summary-heading">{block.heading.replace(/:$/, '')}</p>
            )}
            <ul aria-label={block.heading?.replace(/:$/, '') ?? undefined}>
              {block.items.map((item, at) => (
                <li key={at}>{item}</li>
              ))}
            </ul>
          </div>
        ),
      )}
    </div>
  )
}
