import { useState } from 'react'
import { Link } from 'react-router'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  checkScheduleConflicts,
  disableNightlyRefresh,
  enableNightlyRefresh,
  getBilling,
  getNightlyRefresh,
  previewNightlyRefresh,
} from '../api/endpoints'
import type {
  Account,
  NightlyKeyUse,
  NightlyTimeSlot,
  NightlyRefreshStatus,
  ProviderUsage,
  RefreshSchedule,
  UsageResponse,
} from '../api/types'
import { BILLING_QUERY_KEY, creditShortfall } from '../lib/billing'
import { dateTime, listed, percent, shortDate } from '../lib/format'
import { DATA_PROVIDER_NAMES, hasKey } from '../lib/keyCoverage'
import {
  ALL_THE_PLAN_ALLOWS,
  busiestSlot,
  DEFAULT_TIME_ZONE,
  heldBy,
  inTimeZone,
  limitFromServer,
  limitParams,
  limitToServer,
  NIGHTLY_QUERY_KEY,
  otherTimeZones,
  PRICE_KEYS,
  PRICE_LIMIT_CHOICES,
  SET_HOLDS,
  slotFor,
  slotSpan,
  timeZoneLabel,
  EVERYTHING,
  MAX_CUSTOM_SYMBOLS,
  UNIVERSE_CHOICES,
  US_TIME_ZONES,
  type NightlyUniverse,
  type PriceKey,
} from '../lib/nightlyRefresh'
import { DEFAULT_SCHEDULE } from '../lib/schedule'
import { requestLimit } from '../lib/usage'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'
import { PresetOrCustom } from './PresetOrCustom'
import { ScheduleFields } from './ScheduleFields'
import { SearchBox } from './SearchBox'
import { Stat } from './Stat'
import { ReadMore } from './ReadMore'
import { Card } from '../components/Card'

/** Opting in to, and the status of, the nightly refresh of the user's own screener. */
export function NightlyRefreshCard({
  account,
  usage,
}: {
  account: Account
  /** The keys' plan usage, to weigh what a refresh uses against. */
  usage?: UsageResponse
}) {
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey: NIGHTLY_QUERY_KEY, queryFn: getNightlyRefresh })
  const billing = useQuery({ queryKey: BILLING_QUERY_KEY, queryFn: getBilling })
  const shortfall = creditShortfall(billing.data, 'refresh')
  const [time, setTime] = useState<string | null>(null)
  const [schedule, setSchedule] = useState<RefreshSchedule | null>(null)
  const [conflicts, setConflicts] = useState<string[]>([])
  const [zone, setZone] = useState<string | null>(null)
  const [keys, setKeys] = useState<PriceKey[] | null>(null)
  const [limits, setLimits] = useState<Partial<Record<PriceKey, number>>>({})
  const [universes, setUniverses] = useState<NightlyUniverse[] | null>(null)
  const [custom, setCustom] = useState<string[] | null>(null)
  const onChanged = (data: NightlyRefreshStatus) => {
    queryClient.setQueryData(NIGHTLY_QUERY_KEY, data)
    setTime(null)
    setSchedule(null)
    setConflicts([])
    setZone(null)
    setKeys(null)
    setLimits({})
    setUniverses(null)
    setCustom(null)
  }
  const enable = useMutation({
    mutationFn: enableNightlyRefresh,
    onSuccess: onChanged,
  })
  const disable = useMutation({ mutationFn: disableNightlyRefresh, onSuccess: onChanged })
  // Each attempt clears what the other left, so turning it off never shows why turning
  // it on failed earlier.
  const turn = (on: boolean) => {
    enable.reset()
    disable.reset()
    if (on) void saveChecked()
    else disable.mutate()
  }
  const data = status.data
  const busy = enable.isPending || disable.isPending
  const hasFinnhub = Boolean(account.finnhub?.configured)
  const shownTime = time ?? data?.refresh_time ?? '20:30'
  const shownZone = zone ?? data?.time_zone ?? DEFAULT_TIME_ZONE
  const savedSchedule = data?.schedule ?? DEFAULT_SCHEDULE
  const shownSchedule = schedule ?? savedSchedule
  /** Chosen dates with none picked: it would never run. */
  const noDates = shownSchedule.frequency === 'dates' && (shownSchedule.dates ?? []).length === 0
  // Until the user chooses, a new refresh uses Tiingo alone for prices, the free plan that
  // serves the most, and a refresh already on uses what it stored.
  const available = PRICE_KEYS.filter((key) => hasKey(account, key))
  // Finnhub's key is always stored, for the metrics; it fetches price histories only when
  // a limit was chosen for it, as a paid plan's candles.
  const savedKeys = data?.enabled
    ? available.filter((key) =>
        key === 'finnhub'
          ? data.price_history_limits?.finnhub !== undefined
          : (data.providers ?? []).includes(key),
      )
    : available.filter((key) => key === 'tiingo')
  const shownKeys = keys ?? savedKeys
  // Each price-history key has its own nightly limit: the one stored, or its free plan's
  // allowance until the user chooses.
  const savedLimit = (key: PriceKey) =>
    limitFromServer(data?.enabled ? data.price_history_limits?.[key] : undefined, key)
  const shownLimit = (key: PriceKey) => limits[key] ?? savedLimit(key)
  const serverLimits = Object.fromEntries(
    shownKeys.map((key) => [key, limitToServer(shownLimit(key))]),
  ) as Partial<Record<PriceKey, number | null>>
  const savedUniverses = data?.universes ?? EVERYTHING
  const shownUniverses = universes ?? savedUniverses
  const savedCustom = data?.custom_symbols ?? []
  const shownCustom = custom ?? savedCustom
  /** Nothing chosen: the server refuses a refresh of nothing. */
  const nothing = shownUniverses.length === 0 && shownCustom.length === 0
  const changed =
    (time !== null && time !== data?.refresh_time) ||
    (schedule !== null && JSON.stringify(schedule) !== JSON.stringify(savedSchedule)) ||
    (zone !== null && zone !== data?.time_zone) ||
    (keys !== null && keys.join() !== savedKeys.join()) ||
    shownKeys.some((key) => shownLimit(key) !== savedLimit(key)) ||
    (universes !== null && universes.join() !== savedUniverses.join()) ||
    (custom !== null && custom.join() !== savedCustom.join())
  const choice = {
    refresh_time: shownTime,
    time_zone: shownZone,
    schedule: shownSchedule,
    use_keys: ['finnhub' as const, ...shownKeys],
    price_history_limits: serverLimits,
    universes: shownUniverses,
    custom_symbols: shownCustom,
  }
  const preview = useQuery({
    queryKey: [
      'nightly-preview',
      choice.use_keys.join(),
      limitParams(serverLimits).join(),
      shownUniverses.join(),
      shownCustom.join(),
    ],
    queryFn: () =>
      previewNightlyRefresh(
        choice.use_keys,
        limitParams(serverLimits),
        shownUniverses,
        shownCustom,
      ),
    enabled: hasFinnhub && Boolean(data?.available),
    placeholderData: keepPreviousData,
  })
  /** Save, unless the new times would run into scheduled picks: then say where, and let
   * the person save anyway or change them. */
  const saveChecked = async () => {
    try {
      const found = await checkScheduleConflicts({ nightly: choice })
      if (found.warnings.length > 0) {
        setConflicts(found.warnings)
        return
      }
    } catch {
      // The check is a courtesy: if it cannot run, saving goes ahead.
    }
    enable.mutate(choice)
  }
  const error = enable.error ?? disable.error ?? status.error
  /** Off, and this browser has no Finnhub key to turn it on with. */
  const needsFinnhub = Boolean(data?.available && !data.enabled && !hasFinnhub)

  return (
    <Card
      title="Nightly Screener Refresh"
      id="nightly-refresh"
      className="card stack"
      style={{ gap: 14 }}
    >
      <div>
        <div className="heading-with-info">
          <h2>Nightly Screener Refresh</h2>
          <InfoTip topic="nightlyRefresh" />
        </div>
        <ReadMore
          more={
            <>
              <p>
                It uses the SEC’s list of stocks and their financials, Finnhub’s list of ETFs and
                its metrics, and price-history columns (momentum, volatility, drawdown, factor
                betas) from the price keys you choose below. Every stock and ETF takes about four
                hours at Finnhub’s free pace of 60 requests a minute (three with a Tiingo key, which
                prices every ETF in one request), an hour and a half at 150, and under 20 minutes at
                900; since you pay for the server’s time, a faster plan is also cheaper. The S&P 500
                and a few tickers of your own take minutes. The ETFs already in your screener are
                refreshed every night; once a week, the refresh also looks through every US ETF for
                new ones, which takes about an hour longer.
              </p>
              <p>
                It runs while your browser is closed, so turning it on stores your market data keys
                on PyQxel’s server, encrypted; never your Anthropic key. Turning it off, or deleting
                your account, deletes them at once.
              </p>
            </>
          }
        >
          Rebuilds your own screener of US stocks and ETFs from your keys, on the schedule you
          choose.
        </ReadMore>
      </div>

      {data?.available && shortfall && (
        <Notice tone="warning">
          {data.enabled ? 'Your refresh is paused. ' : ''}
          {shortfall} <Link to="/settings/billing#billing">Billing</Link>
        </Notice>
      )}
      {data && !data.available && (
        <Notice tone="warning">
          This server cannot store keys yet, so the nightly refresh is not available. Its owner
          needs to set CREDENTIALS_ENCRYPTION_KEY.
        </Notice>
      )}
      <div className="filter-row" style={{ alignItems: 'flex-end' }}>
        <label className="filter-row" style={{ alignItems: 'center', gap: 10, flexBasis: '100%' }}>
          <input
            type="checkbox"
            // Checked only once the server says it is on: never before a Finnhub key is
            // added. Turning it off is never blocked, with or without the key.
            checked={Boolean(data?.enabled)}
            disabled={!data?.available || busy || (!data.enabled && !hasFinnhub)}
            aria-describedby={needsFinnhub ? 'nightly-needs-finnhub' : undefined}
            onChange={(event) => turn(event.target.checked)}
          />
          <span>Refresh my own screener on a schedule</span>
        </label>
        {needsFinnhub && (
          // On a line of its own, right under the box it explains.
          <p
            id="nightly-needs-finnhub"
            className="disclaimer"
            style={{ margin: 0, flexBasis: '100%' }}
          >
            To turn this on, add a Finnhub key in <Link to="/settings#provider-keys">Settings</Link>
            . Finnhub’s free plan is enough: it lists the stocks and ETFs and supplies their
            metrics.
          </p>
        )}
        <label className="field" style={{ width: 150 }}>
          <span>Start at</span>
          <input
            type="time"
            value={shownTime}
            disabled={!data?.available || busy || !hasFinnhub}
            onChange={(event) => setTime(event.target.value)}
          />
        </label>
        <label className="field" style={{ width: 300, maxWidth: '100%' }}>
          <span>Time zone</span>
          <select
            value={shownZone}
            disabled={!data?.available || busy || !hasFinnhub}
            onChange={(event) => setZone(event.target.value)}
          >
            <optgroup label="United States">
              {US_TIME_ZONES.map((us) => (
                <option key={us.value} value={us.value}>
                  {us.label}
                </option>
              ))}
            </optgroup>
            <optgroup label="Elsewhere">
              {otherTimeZones().map((other) => (
                <option key={other} value={other}>
                  {timeZoneLabel(other)}
                </option>
              ))}
            </optgroup>
          </select>
        </label>
        {data?.enabled && changed && hasFinnhub && (
          <button
            type="button"
            className="button primary"
            disabled={busy || !shownTime || nothing || noDates}
            onClick={() => void saveChecked()}
          >
            Save changes
          </button>
        )}
      </div>
      <ScheduleFields
        schedule={shownSchedule}
        onChange={(next) => {
          setConflicts([])
          setSchedule(next)
        }}
        baseTime={shownTime}
        disabled={!data?.available || busy || !hasFinnhub}
      />
      {noDates && (
        <p className="disclaimer" style={{ margin: 0 }}>
          Choose at least one date for it to run on.
        </p>
      )}
      {conflicts.length > 0 && (
        <Notice tone="warning">
          <div className="stack" style={{ gap: 6 }}>
            <span>This would run into your scheduled Claude’s Picks:</span>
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
                  enable.mutate(choice)
                }}
              >
                Save anyway
              </button>
              <button type="button" className="button ghost small" onClick={() => setConflicts([])}>
                Change it
              </button>
            </div>
          </div>
        </Notice>
      )}
      {data?.enabled &&
        data.latest_run?.status === 'running' &&
        savedKeys.some((key) => !shownKeys.includes(key)) && (
          <p className="disclaimer" style={{ margin: 0 }}>
            A refresh is running now. Saving stops it within seconds, so it sends nothing more on
            the key you unticked; your universe from before is kept.
          </p>
        )}

      {data?.available && hasFinnhub && (data.time_slots?.length ?? 0) > 0 && (
        <SharingNote slots={data.time_slots ?? []} time={shownTime} zone={shownZone} />
      )}

      {data?.enabled && !hasFinnhub && (
        <Notice>
          It is on, with the keys stored on the server. You can turn it off here at any time. To
          change its keys, time, number of stocks, or what it refreshes, add your Finnhub key above
          first.
        </Notice>
      )}

      {data?.available && hasFinnhub && (
        <div className="stack" style={{ gap: 10 }}>
          <fieldset className="stack" style={{ gap: 8, border: 0, margin: 0, padding: 0 }}>
            <legend className="heading-with-info" style={{ padding: 0 }}>
              <span>What to refresh</span>
              <InfoTip topic="nightlyUniverse" />
            </legend>
            <div className="filter-row" style={{ alignItems: 'center' }}>
              {UNIVERSE_CHOICES.filter(
                // A set another ticked set holds entirely is left out, and named in the
                // line below, until that one is unticked.
                (option) => heldBy(option.value, shownUniverses) === null,
              ).map((option) => (
                <label
                  key={option.value}
                  className="filter-row"
                  style={{ alignItems: 'center', gap: 6 }}
                >
                  <input
                    type="checkbox"
                    checked={shownUniverses.includes(option.value)}
                    disabled={busy}
                    onChange={(event) =>
                      setUniverses(
                        UNIVERSE_CHOICES.map((choice) => choice.value).filter((value) =>
                          value === option.value
                            ? event.target.checked
                            : shownUniverses.includes(value),
                        ),
                      )
                    }
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
            <HeldSets chosen={shownUniverses} />
            <div className="stack" style={{ gap: 6 }}>
              <div className="heading-with-info">
                <span>Also refresh these tickers</span>
                <InfoTip topic="nightlyCustom" />
              </div>
              {shownCustom.length > 0 && (
                <ul className="filter-row" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
                  {shownCustom.map((symbol) => (
                    <li key={symbol} className="chip">
                      <span>{symbol}</span>
                      <button
                        type="button"
                        className="chip-remove"
                        aria-label={`Remove ${symbol}`}
                        disabled={busy}
                        onClick={() => setCustom(shownCustom.filter((other) => other !== symbol))}
                      >
                        ×
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {shownCustom.length < MAX_CUSTOM_SYMBOLS && (
                <div style={{ maxWidth: 360 }}>
                  <SearchBox
                    label="Add a stock or ETF to refresh"
                    placeholder="Add a ticker or company"
                    clearOnSelect
                    onSelect={(symbol) => {
                      const upper = symbol.toUpperCase()
                      if (!shownCustom.includes(upper)) setCustom([...shownCustom, upper])
                    }}
                  />
                </div>
              )}
            </div>
            {nothing && (
              <Notice tone="warning">
                Choose at least one set above or add a ticker, or there is nothing to refresh.
              </Notice>
            )}
          </fieldset>
          <div className="filter-row" style={{ alignItems: 'center' }}>
            <span>Price-history keys it may use:</span>
            {available.length === 0 && <span className="muted">none in this browser</span>}
            {available.map((key) => (
              <label key={key} className="filter-row" style={{ alignItems: 'center', gap: 6 }}>
                <input
                  type="checkbox"
                  checked={shownKeys.includes(key)}
                  disabled={busy}
                  onChange={(event) =>
                    setKeys(
                      PRICE_KEYS.filter((k) =>
                        k === key ? event.target.checked : shownKeys.includes(k),
                      ),
                    )
                  }
                />
                <span>{DATA_PROVIDER_NAMES[key]}</span>
              </label>
            ))}
          </div>
          {shownKeys.length > 0 && (
            <div className="stack" style={{ gap: 8 }}>
              <div className="heading-with-info">
                <span>Price histories each key fetches a night</span>
                <InfoTip topic="nightlyPriceLimits" />
              </div>
              {shownKeys.map((key) => (
                <div key={key} className="stack" style={{ gap: 4 }}>
                  <span className="muted">{DATA_PROVIDER_NAMES[key]}</span>
                  <PresetOrCustom
                    label={`Stocks and ETFs ${DATA_PROVIDER_NAMES[key]} fetches price histories for`}
                    presets={PRICE_LIMIT_CHOICES[key]}
                    value={shownLimit(key)}
                    onChange={(value) => setLimits((now) => ({ ...now, [key]: value }))}
                    min={0}
                    max={ALL_THE_PLAN_ALLOWS - 1}
                    unit="stocks and ETFs, largest first"
                  />
                </div>
              ))}
            </div>
          )}
          <KeyUseTable
            uses={preview.data?.key_use ?? []}
            reports={usage?.providers ?? []}
            loading={preview.isLoading}
          />
        </div>
      )}

      {data && <RefreshStatus status={data} />}
      {error !== null && <ErrorNotice error={error} />}
    </Card>
  )
}

function RefreshStatus({ status }: { status: NightlyRefreshStatus }) {
  const latest = status.latest_run
  const success = status.last_success
  return (
    <>
      {status.enabled && (
        <p className="disclaimer">
          Stored, encrypted:{' '}
          {(status.providers ?? []).map((p) => DATA_PROVIDER_NAMES[p]).join(', ')}
          {status.keys_updated_at && ` (since ${dateTime(status.keys_updated_at)})`}. Changing a key
          above updates the stored copy.
        </p>
      )}
      {latest?.status === 'running' && (
        <Notice>
          Refreshing now, since {dateTime(latest.started_at)}. It takes from a few minutes to a few
          hours, depending on what it refreshes.
        </Notice>
      )}
      {latest?.status === 'succeeded' && (latest.notes ?? []).length > 0 && (
        <Notice>
          <p style={{ margin: 0 }}>The latest refresh, {dateTime(latest.started_at)}:</p>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
            {(latest.notes ?? []).map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </Notice>
      )}
      {latest?.status === 'stopped' && (
        <Notice>
          The latest refresh, {dateTime(latest.started_at)}, was stopped: {latest.error}
        </Notice>
      )}
      {latest?.status === 'failed' && (
        <Notice tone="warning">
          The latest refresh, {dateTime(latest.started_at)}, failed: {latest.error}
        </Notice>
      )}
      {(status.enabled || success) && (
        <div className="stats">
          <Stat
            info="nightlyLastRefresh"
            label="Last refresh"
            value={success?.finished_at ? dateTime(success.finished_at) : 'Not yet'}
            detail={
              success?.prices_as_of ? `Prices as of ${shortDate(success.prices_as_of)}` : undefined
            }
          />
          <Stat
            info="nightlyStocks"
            label="In your screener"
            value={success?.stocks?.toLocaleString() ?? '–'}
          />
          <Stat
            info="nightlyPriced"
            label="With price history"
            value={success?.priced?.toLocaleString() ?? '–'}
          />
          {status.enabled && (
            <Stat
              info="nightlyNextRefresh"
              label="Next refresh"
              value={
                status.next_run_at
                  ? inTimeZone(status.next_run_at, status.time_zone ?? DEFAULT_TIME_ZONE)
                  : '–'
              }
              detail="Starts within the hour after"
            />
          )}
        </div>
      )}
    </>
  )
}

/** What one refresh sends on each key, and its share of each plan's daily or monthly limit. */
function KeyUseTable({
  uses,
  reports,
  loading,
}: {
  uses: NightlyKeyUse[]
  reports: ProviderUsage[]
  loading: boolean
}) {
  if (loading) return <p className="muted">Working out what a refresh would use…</p>
  if (uses.length === 0) return null
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="heading-with-info">
        <h3>What one refresh uses</h3>
        <InfoTip topic="nightlyKeyUse" />
      </div>
      <ul className="stack" style={{ gap: 4, margin: 0, paddingLeft: 18 }}>
        {uses.map((use) => (
          <li key={use.provider}>
            <strong>{DATA_PROVIDER_NAMES[use.provider]}</strong>, {keyPurpose(use.provider)}:
            about{' '}
            {use.requests.toLocaleString('en-US')} requests.{' '}
            {shareOf(
              use,
              reports.find((report) => report.provider === use.provider),
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

/** How many other refreshes start alongside one at `time` in `zone`, which split the
 * server's time with it, and the hour most others have chosen. */
function SharingNote({
  slots,
  time,
  zone,
}: {
  slots: NightlyTimeSlot[]
  time: string
  zone: string
}) {
  const mine = slotFor(slots, time, zone)
  const busiest = busiestSlot(slots)
  const count = (others: number) =>
    others === 1
      ? '1 other user’s refresh'
      : `${others.toLocaleString('en-US')} other users’ refreshes`
  return (
    <div className="stack" style={{ gap: 4 }}>
      <div className="heading-with-info">
        <strong>Sharing the server</strong>
        <InfoTip topic="nightlySharing" />
      </div>
      <p style={{ margin: 0, color: 'var(--text-secondary)' }}>
        {!mine
          ? 'Choose a time to see how many other refreshes start with yours.'
          : mine.others === 0
            ? 'No other refresh starts with yours, so it pays for all of its server time.'
            : `${count(mine.others)} start with yours and split the server’s time with it.`}{' '}
        {busiest && busiest !== mine
          ? `Most start from ${slotSpan(busiest, zone)}.`
          : ''}
      </p>
    </div>
  )
}

/** What a refresh uses `provider` for: Finnhub lists the stocks and supplies their
 * metrics, and the rest fetch price histories. */
function keyPurpose(provider: NightlyKeyUse['provider']): string {
  return provider === 'finnhub' ? 'for the stock list and fundamentals' : 'for price histories'
}

/** The held sets' names as they read inside a sentence. */
const HELD_NAMES: Partial<Record<NightlyUniverse, string>> = {
  nasdaq: 'stocks listed on Nasdaq',
  sp500: 'the S&P 500',
  nasdaq100: 'the Nasdaq-100',
  international: 'US-listed international stocks',
}

/** One line naming the sets each ticked set already holds, which are left out of the
 * checkboxes while it is ticked. */
function HeldSets({ chosen }: { chosen: NightlyUniverse[] }) {
  const name = (value: NightlyUniverse) =>
    UNIVERSE_CHOICES.find((choice) => choice.value === value)?.label ?? value
  const lines = chosen
    .filter((set) => heldBy(set, chosen) === null && (SET_HOLDS[set]?.length ?? 0) > 0)
    .map(
      (set) =>
        `${name(set)} includes ${listed(SET_HOLDS[set]!.map((held) => HELD_NAMES[held] ?? name(held)))}.`,
    )
  if (lines.length === 0) return null
  return (
    <p className="muted" style={{ margin: 0 }}>
      {lines.join(' ')}
    </p>
  )
}

/** How a refresh's requests on one key compare with that key's plan, in words. */
function shareOf(use: NightlyKeyUse, report: ProviderUsage | undefined): string {
  if (use.provider === 'finnhub') {
    // The refresh sends 85% of the key's limit a minute, as Finnhub reports it (60 on the
    // free plan), so a paid plan's refresh takes, and costs, that much less.
    const limit = requestLimit(report, 'minute')?.limit || 60
    const minutes = Math.ceil(use.requests / Math.floor(limit * 0.85))
    return `No daily limit; paced under its ${limit.toLocaleString('en-US')} a minute, which takes about ${minutes.toLocaleString('en-US')} minutes.`
  }
  const day = requestLimit(report, 'day')
  const hour = requestLimit(report, 'hour')
  const parts: string[] = []
  if (day?.limit) {
    const share = use.requests / day.limit
    parts.push(
      `${percent(Math.min(share, 9.99), 0)} of its ${day.limit.toLocaleString('en-US')} a day${share >= 1 ? ': it would use up the day, and stop there' : ''}`,
    )
  }
  if (hour?.limit && use.requests > 0) {
    parts.push(
      `${percent(Math.min(use.requests / hour.limit, 9.99), 0)} of its ${hour.limit.toLocaleString('en-US')} an hour`,
    )
  }
  const symbols = report?.limits?.find((limit) => limit.unit === 'symbols')
  if (symbols?.limit && use.requests > 0) {
    parts.push(
      `up to ${percent(Math.min(use.requests / symbols.limit, 1), 0)} of its ${symbols.limit.toLocaleString('en-US')} different symbols a month, fewer as the same stocks repeat each night`,
    )
  }
  return parts.length > 0 ? `That is ${parts.join(', ')}.` : ''
}
