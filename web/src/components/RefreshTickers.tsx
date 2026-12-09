import { useState } from 'react'
import { Link } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { getRefreshTickers } from '../api/endpoints'
import type { RefreshTicker } from '../api/types'
import { listed, shortDate } from '../lib/format'
import { storedPageSize } from '../lib/paging'
import { writeStored } from '../lib/storage'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'
import { Pager } from './Pager'

const PAGE_SIZE_KEY = 'pyqxel.refreshTickersPageSize'

const SET_NAMES: Record<RefreshTicker['sets'][number], string> = {
  added: 'Added by you',
  sp500: 'S&P 500',
  nasdaq100: 'Nasdaq-100',
  nasdaq: 'Nasdaq',
  international: 'International',
  us_stocks: 'US stocks',
  us_etfs: 'US ETFs',
}

const SHOWING = {
  all: 'All',
  in_screener: 'In the screener',
  missing: 'Not in it yet',
} as const

type Showing = keyof typeof SHOWING

/** Whether a row matches the text searched for, by ticker or name. */
function matches(row: RefreshTicker, text: string): boolean {
  const wanted = text.trim().toLowerCase()
  if (!wanted) return true
  return (
    row.symbol.toLowerCase().includes(wanted) || (row.name ?? '').toLowerCase().includes(wanted)
  )
}

/** Says whether the stored screener holds a ticker, and if not, why. */
function Status({ row }: { row: RefreshTicker }) {
  if (row.status === 'in_screener')
    return (
      <span className="badge good">
        In screener
      </span>
    )
  if (row.status === 'next_refresh') return <span className="badge">Next refresh</span>
  return <span className="badge warning">Not held: too small or no figures</span>
}

/**
 * Every ticker the user's nightly refresh would fetch with its current settings, searchable,
 * each marked with whether the stored screener holds it (and when it was refreshed). It is
 * built from stored data, so opening it asks no provider.
 */
export function RefreshTickers() {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [showing, setShowing] = useState<Showing>('all')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(() => storedPageSize(PAGE_SIZE_KEY))
  const tickers = useQuery({
    queryKey: ['refresh-tickers'],
    queryFn: getRefreshTickers,
    enabled: open,
    staleTime: 5 * 60_000,
  })
  const all = tickers.data?.tickers ?? []
  const rows = all.filter(
    (row) =>
      matches(row, text) &&
      (showing === 'all' ||
        (showing === 'in_screener' ? row.status === 'in_screener' : row.status !== 'in_screener')),
  )
  const pages = Math.max(1, Math.ceil(rows.length / pageSize))
  const current = Math.min(page, pages)
  const shown = rows.slice((current - 1) * pageSize, current * pageSize)

  return (
    <section id="refresh-tickers" className="card stack" style={{ gap: 8 }}>
      <details
        className="picks-candidates"
        onToggle={(event) => setOpen((event.target as HTMLDetailsElement).open)}
      >
        <summary>
          See every ticker the screener would refresh
          {tickers.data ? ` (${all.length.toLocaleString('en-US')})` : ''}
        </summary>
        <div className="stack" style={{ gap: 8, marginTop: 8 }}>
          <div className="heading-with-info">
            <span className="disclaimer">
              {tickers.data
                ? `${tickers.data.in_screener.toLocaleString('en-US')} of them are in your screener now${
                    tickers.data.refreshed_at
                      ? `, from the refresh of ${shortDate(tickers.data.refreshed_at)}`
                      : ''
                  }.`
                : 'Built from stored data, so it costs no requests.'}
            </span>
            <InfoTip topic="refreshTickers" />
          </div>
          <div className="filter-row" style={{ alignItems: 'flex-end' }}>
            <label className="field" style={{ maxWidth: 360 }}>
              <span>Search the tickers</span>
              <input
                type="search"
                placeholder="Ticker or name"
                value={text}
                onChange={(event) => {
                  setText(event.target.value)
                  setPage(1)
                }}
              />
            </label>
            <label className="field">
              <span>Show</span>
              <select
                value={showing}
                onChange={(event) => {
                  setShowing(event.target.value as Showing)
                  setPage(1)
                }}
              >
                {Object.entries(SHOWING).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {tickers.isLoading && <span className="muted">Loading the tickers…</span>}
          {tickers.error !== null && <ErrorNotice error={tickers.error} />}
          {tickers.data && !tickers.data.enabled && (
            <span className="muted">Turn on the nightly refresh above to see what it covers.</span>
          )}
          {tickers.data?.notes?.map((note) => (
            <p key={note} className="disclaimer">
              {note}
            </p>
          ))}
          {tickers.data?.enabled && rows.length === 0 && (
            <span className="muted">
              None match. Add a ticker under “Also refresh these tickers” to have it fetched.
            </span>
          )}
          {shown.length > 0 && (
            <div className="table-wrap">
              <table className="data refresh-ticker-table">
                <thead>
                  <tr>
                    <th>Ticker</th>
                    <th>Name</th>
                    <th>Group</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((row) => (
                    <tr key={row.symbol}>
                      <td>
                        <Link to={`/stocks/${row.symbol}`} className="refresh-ticker-symbol">
                          {row.symbol}
                        </Link>
                      </td>
                      <td>{row.name}</td>
                      <td className="muted">{listed(row.sets.map((set) => SET_NAMES[set]))}</td>
                      <td>
                        <Status row={row} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {rows.length > 0 && (
            <Pager
              page={current}
              pageSize={pageSize}
              total={rows.length}
              onPage={setPage}
              onPageSize={(size) => {
                setPageSize(size)
                setPage(1)
                writeStored(PAGE_SIZE_KEY, String(size))
              }}
              noun="tickers"
            />
          )}
        </div>
      </details>
    </section>
  )
}
