import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import {
  checkScheduleConflicts,
  deletePicksSchedule,
  getBilling,
  getPicksSchedule,
  savePicksSchedule,
} from '../api/endpoints'
import type { PicksRequest, PicksScheduleSettings, PicksScheduleStatus } from '../api/types'
import { BILLING_QUERY_KEY, creditShortfall } from '../lib/billing'
import { inZoneAndEastern, timeZoneLabel } from '../lib/nightlyRefresh'
import { providerKeys } from '../lib/providerKeys'
import { money } from '../lib/format'
import { MONTH_DAYS, WEEKDAYS } from '../lib/schedule'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { ReadMore } from './ReadMore'
import { Card } from '../components/Card'

const SCHEDULE_KEY = ['picks-schedule'] as const

const browserZone = (): string => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'America/New_York'
  } catch {
    return 'America/New_York'
  }
}

interface Draft {
  weeklyOn: boolean
  weekday: number
  weeklyTime: string
  monthlyOn: boolean
  monthDay: number
  monthlyTime: string
}

function draftOf(status: PicksScheduleStatus | undefined): Draft {
  return {
    weeklyOn: Boolean(status?.weekly),
    weekday: status?.weekly?.weekday ?? 6,
    weeklyTime: status?.weekly?.time ?? '09:00',
    monthlyOn: Boolean(status?.monthly),
    monthDay: status?.monthly?.month_day ?? -1,
    monthlyTime: status?.monthly?.time ?? '09:00',
  }
}

/**
 * Claude's Picks made by themselves, weekly (to hold a week; Sunday by default), monthly
 * (to hold a month; the last day by default), or both, with the settings of the form
 * above. Saving checks the times against the screener refresh and says where they would
 * meet, letting the person keep them anyway.
 */
export function PicksSchedule({ request }: { request: () => PicksRequest }) {
  // What the next save would send, for the line that says what each run uses.
  const asked = request()
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey: SCHEDULE_KEY, queryFn: getPicksSchedule })
  const billing = useQuery({ queryKey: BILLING_QUERY_KEY, queryFn: getBilling })
  const shortfall = creditShortfall(billing.data, 'picks')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [conflicts, setConflicts] = useState<string[]>([])
  const shown = draft ?? draftOf(status.data)
  const edit = (next: Partial<Draft>) => {
    setConflicts([])
    setDraft({ ...shown, ...next })
  }
  const done = (data: PicksScheduleStatus) => {
    queryClient.setQueryData(SCHEDULE_KEY, data)
    setDraft(null)
    setConflicts([])
  }
  const save = useMutation({ mutationFn: savePicksSchedule, onSuccess: done })
  const stop = useMutation({ mutationFn: deletePicksSchedule, onSuccess: done })
  const settings = (): PicksScheduleSettings => ({
    weekly: shown.weeklyOn ? { weekday: shown.weekday, time: shown.weeklyTime } : null,
    monthly: shown.monthlyOn ? { month_day: shown.monthDay, time: shown.monthlyTime } : null,
    time_zone: status.data?.time_zone ?? browserZone(),
    request: request(),
  })
  const saveChecked = async () => {
    const chosen = settings()
    try {
      const found = await checkScheduleConflicts({ picks: chosen })
      if (found.warnings.length > 0) {
        setConflicts(found.warnings)
        return
      }
    } catch {
      // The check is a courtesy: if it cannot run, saving goes ahead.
    }
    save.mutate(chosen)
  }
  const data = status.data
  const hasKey = Boolean(providerKeys().anthropic)
  const nothing = !shown.weeklyOn && !shown.monthlyOn
  const busy = save.isPending || stop.isPending
  const zone = data?.time_zone ?? browserZone()

  return (
    <Card
      title="Make Picks on a Schedule"
      id="picks-schedule"
      className="card stack"
      style={{ gap: 12 }}
    >
      <div>
        <div className="heading-with-info">
          <h2>Make Picks on a Schedule</h2>
          <InfoTip topic="picksSchedule" />
        </div>
        <ReadMore more="It runs while your browser is closed, so saving stores your Anthropic key and market data keys on PyQxel’s server, encrypted; turning it off deletes them.">
          Claude makes new picks by itself, with the settings above, and saves each list. Times are
          in {timeZoneLabel(zone)}.
        </ReadMore>
      </div>
      <ScheduledRunUses
        saved={data?.enabled ? (data.request ?? null) : null}
        asked={asked}
        recurring={asked.profile?.recurring === true}
      />
      {data?.enabled && data.request && <FixedCashWarning saved={data.request} />}
      {data && !data.available && (
        <Notice tone="warning">
          This server cannot store keys yet, so scheduled picks are not available.
        </Notice>
      )}
      {data?.available && shortfall && (
        <Notice tone="warning">
          {shortfall} <Link to="/settings/billing#billing">Billing</Link>
        </Notice>
      )}
      <div className="filter-row" style={{ alignItems: 'flex-end' }}>
        <label className="checkbox" style={{ minWidth: 260 }}>
          <input
            type="checkbox"
            checked={shown.weeklyOn}
            disabled={busy}
            onChange={(event) => edit({ weeklyOn: event.target.checked })}
          />
          Every week, to hold for a week
        </label>
        <label className="field" style={{ width: 240, maxWidth: '100%' }}>
          <span>On</span>
          <select
            value={shown.weekday}
            disabled={busy || !shown.weeklyOn}
            onChange={(event) => edit({ weekday: Number(event.target.value) })}
          >
            {WEEKDAYS.map((name, index) => (
              <option key={name} value={index}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label className="field" style={{ width: 130 }}>
          <span>At</span>
          <input
            type="time"
            aria-label="Weekly picks time"
            value={shown.weeklyTime}
            disabled={busy || !shown.weeklyOn}
            onChange={(event) => edit({ weeklyTime: event.target.value || '09:00' })}
          />
        </label>
      </div>
      <div className="filter-row" style={{ alignItems: 'flex-end' }}>
        <label className="checkbox" style={{ minWidth: 260 }}>
          <input
            type="checkbox"
            checked={shown.monthlyOn}
            disabled={busy}
            onChange={(event) => edit({ monthlyOn: event.target.checked })}
          />
          Every month, to hold for a month
        </label>
        <label className="field" style={{ width: 240, maxWidth: '100%' }}>
          <span>On</span>
          <select
            value={shown.monthDay}
            disabled={busy || !shown.monthlyOn}
            onChange={(event) => edit({ monthDay: Number(event.target.value) })}
          >
            {MONTH_DAYS.map((day) => (
              <option key={day.value} value={day.value}>
                {day.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field" style={{ width: 130 }}>
          <span>At</span>
          <input
            type="time"
            aria-label="Monthly picks time"
            value={shown.monthlyTime}
            disabled={busy || !shown.monthlyOn}
            onChange={(event) => edit({ monthlyTime: event.target.value || '09:00' })}
          />
        </label>
      </div>
      {shown.weeklyOn && shown.monthlyOn && shown.weeklyTime === shown.monthlyTime && (
        <p className="disclaimer" style={{ margin: 0 }}>
          On a day both fall on, they run together in one go.
        </p>
      )}
      {conflicts.length > 0 && (
        <Notice tone="warning">
          <div className="stack" style={{ gap: 6 }}>
            <span>These times run into your screener refresh:</span>
            <ul style={{ margin: 0 }}>
              {conflicts.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
            <div className="filter-row">
              <button
                type="button"
                className="button small"
                onClick={() => {
                  setConflicts([])
                  save.mutate(settings())
                }}
              >
                Save anyway
              </button>
              <button type="button" className="button ghost small" onClick={() => setConflicts([])}>
                Change them
              </button>
            </div>
          </div>
        </Notice>
      )}
      <div className="filter-row" style={{ alignItems: 'center' }}>
        <button
          type="button"
          className="button primary"
          disabled={busy || nothing || !hasKey || data?.available === false}
          onClick={() => void saveChecked()}
        >
          {data?.enabled ? 'Save the schedule' : 'Turn on scheduled picks'}
        </button>
        {data?.enabled && (
          <button
            type="button"
            className="button ghost danger"
            disabled={busy}
            onClick={() => stop.mutate()}
          >
            Turn off and delete the stored keys
          </button>
        )}
        {!hasKey ? (
          <span className="disclaimer">Add an Anthropic key in Settings first.</span>
        ) : (
          nothing &&
          !data?.enabled && (
            <span className="disclaimer">Tick every week or every month above first.</span>
          )
        )}
      </div>
      {data?.enabled && (
        <p className="disclaimer" style={{ margin: 0 }}>
          {data.next_weekly_at &&
            `Next weekly picks: ${inZoneAndEastern(data.next_weekly_at, zone)}. `}
          {data.next_monthly_at &&
            `Next monthly picks: ${inZoneAndEastern(data.next_monthly_at, zone)}. `}
          Each run starts within an hour after its time (later if your screener refresh is still
          running) and takes a few minutes; the list then appears under your saved picks. Saving
          again sends the form’s current settings and your keys as they are now.
        </p>
      )}
      {data?.enabled && data.last_error && (
        <Notice tone="warning">The last scheduled run: {data.last_error}</Notice>
      )}
      {(save.error ?? stop.error ?? status.error) !== null && (
        <ErrorNotice error={save.error ?? stop.error ?? status.error} />
      )}
    </Card>
  )
}

/** What each scheduled run uses, in a line or two: web search (and that Anthropic bills
 * it), the handoff worked in from the last list, and whether the saved schedule differs
 * from the form above. */
function ScheduledRunUses({
  saved,
  asked,
  recurring,
}: {
  /** The request the saved schedule runs, or null when none is saved. */
  saved: PicksRequest | null
  /** What saving now would store, from the form above. */
  asked: PicksRequest
  /** Whether the form's picks are recurring, so the handoff includes the limit buys. */
  recurring: boolean
}) {
  const shown = saved ?? asked
  const search = shown.web_search === true
  const changed = saved !== null && (saved.web_search ?? false) !== (asked.web_search ?? false)
  return (
    <div className="stack" style={{ gap: 4 }}>
      <p className="disclaimer heading-with-info" style={{ margin: 0 }}>
        <span>
          {saved ? 'Each run uses' : 'Each run will use'} web search{' '}
          <strong>{search ? 'on' : 'off'}</strong>
          {search
            ? ', billed by Anthropic to your key per search, on top of the tokens.'
            : '; turn it on under Research and Your Context.'}
          {changed && ' Save again to use the form’s current choice.'}
        </span>
        <InfoTip topic="picksScheduleWebSearch" />
      </p>
      <p className="disclaimer heading-with-info" style={{ margin: 0 }}>
        <span>
          Automatic checks each evening <strong>{shown.automatic_checks ? 'on' : 'off'}</strong>, as
          chosen under What to Pick For.
        </span>
        <InfoTip topic="automaticChecks" />
      </p>
      {shown.whole_screener === true && (
        <p className="disclaimer heading-with-info" style={{ margin: 0 }}>
          <span>
            Scheduled runs skip the first pass over the whole screener and add PyQxel’s 80
            best-scored stocks instead, at no cost. Lists you make here keep it.
          </span>
          <InfoTip topic="picksScheduleFirstPass" />
        </p>
      )}
      <p className="disclaimer heading-with-info" style={{ margin: 0 }}>
        <span>
          Once a list’s week or month is over, the next run adds its handoff
          {recurring ? ' and how its limit buys went' : ''} to the additional context by itself.
        </span>
        <InfoTip topic="picksScheduleHandoff" />
      </p>
    </div>
  )
}

/** A warning that a saved rebuild runs on the cash entered when it was saved, every time,
 * so money already spent or still held as cash could be counted again. */
function FixedCashWarning({ saved }: { saved: PicksRequest }) {
  const byAccount = Object.values(saved.cash_by_portfolio ?? {})
  // Given, the cash per account replaces the one amount.
  const cash =
    byAccount.length > 0
      ? byAccount.reduce((sum, dollars) => sum + dollars, 0)
      : (saved.cash_available ?? 0)
  if (!saved.rebuild || cash <= 0) return null
  return (
    <Notice tone="warning">
      Each scheduled rebuild assumes the same {money(cash, 'USD', 0)} of cash you entered when you
      saved the schedule. Keep cash as a money-market holding in the portfolio instead, and update
      the portfolio after you trade, so each week plans from what you really hold.
    </Notice>
  )
}
