import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { ApiError } from '../api/client'
import { getPeers } from '../api/endpoints'
import type { PeerRow } from '../api/types'
import type { InfoKey } from '../lib/glossary'
import { compact, industryName, number, percent, shortDate, signedPercent } from '../lib/format'
import { PHONE_QUERY, useMediaQuery } from '../lib/useMediaQuery'
import { InfoTip } from './InfoTip'
import { Notice } from './Notice'
import { Card } from '../components/Card'

type PeerReason = NonNullable<PeerRow['reasons']>[number]

interface Column {
  label: string
  info: InfoKey
  value: (row: PeerRow) => number | null | undefined
  show: (value: number) => string
}

const ratio = (value: number) => number(value, 1)
const pct = (value: number) => percent(value, 1)
const signed = (value: number) => signedPercent(value, 1)

/** The figures compared, each shown only when some row has it. */
const COLUMNS: Column[] = [
  { label: 'Market cap', info: 'marketCap', value: (r) => r.market_cap, show: (v) => compact(v) },
  { label: 'P/E', info: 'pe', value: (r) => r.pe_ratio, show: ratio },
  { label: 'P/S', info: 'priceSales', value: (r) => r.price_to_sales, show: ratio },
  { label: 'EV/EBITDA', info: 'evEbitda', value: (r) => r.ev_to_ebitda, show: ratio },
  { label: 'Revenue growth', info: 'revenueGrowth', value: (r) => r.revenue_growth, show: signed },
  {
    label: 'Earnings growth',
    info: 'earningsGrowth',
    value: (r) => r.earnings_growth,
    show: signed,
  },
  {
    label: 'Operating margin',
    info: 'operatingMargin',
    value: (r) => r.operating_margin,
    show: pct,
  },
  { label: 'Net margin', info: 'netMargin', value: (r) => r.net_margin, show: pct },
  { label: 'ROE', info: 'roe', value: (r) => r.return_on_equity, show: pct },
  { label: '6-month return', info: 'return6m', value: (r) => r.return_6m, show: signed },
  { label: '1-year return', info: 'week52Return', value: (r) => r.return_1y, show: signed },
  { label: 'Volatility', info: 'volatility', value: (r) => r.volatility, show: pct },
  { label: 'Beta', info: 'beta', value: (r) => r.beta, show: (v) => number(v, 2) },
]

/** Why a company is in the table, in plain words: in the same industry by the screener,
 * named as a competitor by a data provider, or both. */
function whyPeer(reasons: PeerReason[]): string {
  const industry = reasons.includes('industry')
  const named = reasons.some((reason) => reason !== 'industry')
  if (industry && named) return 'Same industry, named as a competitor'
  return industry ? 'Same industry' : named ? 'Named as a competitor' : ''
}

/** A stock beside a few competitors, with the figures that compare them. */
export function PeersCard({ symbol }: { symbol: string }) {
  const peers = useQuery({
    queryKey: ['peers', symbol],
    queryFn: () => getPeers(symbol),
    retry: (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
  })
  const table = peers.data
  const columns = table
    ? COLUMNS.filter((column) => table.rows.some((row) => column.value(row) != null))
    : []
  const hasPeers = table ? table.rows.length > 1 : false
  // On a phone each company is a card of labeled figures, so nothing scrolls sideways.
  const phone = useMediaQuery(PHONE_QUERY)

  return (
    <Card title="Peers" id="peers" aria-busy={peers.isLoading}>
      <div className="card-header">
        <div>
          <div className="heading-with-info">
            <h2>Peers</h2>
            <InfoTip topic="peerTable" />
          </div>
          <div className="subtitle">
            {table?.industry
              ? `Competitors in ${industryName(table.industry)} and those providers list`
              : 'Competitors providers list, and stocks of its industry and size'}
          </div>
        </div>
      </div>
      {peers.error ? (
        <Notice tone="error">{(peers.error as Error).message}</Notice>
      ) : !table ? (
        <div className="empty">
          <span className="visually-hidden">Loading</span>
          <div className="spinner" style={{ margin: '0 auto' }} />
        </div>
      ) : (
        <div className="stack" style={{ gap: 12 }}>
          {hasPeers && (
            <div className={phone ? 'holdings-cards' : 'table-wrap'}>
              <table className="data peers-table">
                <thead className={phone ? 'visually-hidden' : undefined}>
                  <tr>
                    <th>Company</th>
                    <th>
                      Why
                      <InfoTip topic="peerReasons" />
                    </th>
                    {columns.map((column) => (
                      <th key={column.label} className="num">
                        {column.label}
                        <InfoTip topic={column.info} />
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {table.rows.map((row) => (
                    <tr key={row.symbol} className={row.subject ? 'peer-subject' : undefined}>
                      <td className="peer-company">
                        {row.subject ? (
                          <strong>{row.symbol}</strong>
                        ) : (
                          <Link to={`/stocks/${encodeURIComponent(row.symbol)}`}>{row.symbol}</Link>
                        )}
                        {row.name && <span className="subtitle"> {row.name}</span>}
                      </td>
                      <td className="muted peer-why" data-label="Why">
                        {row.subject
                          ? 'This stock'
                          : whyPeer(row.reasons ?? [])}
                      </td>
                      {columns.map((column) => {
                        const value = column.value(row)
                        return (
                          <td key={column.label} className="num" data-label={column.label}>
                            {value == null ? '–' : column.show(value)}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {table.notice && <Notice>{table.notice}</Notice>}
          {hasPeers && table.screener_as_of && (
            <p className="disclaimer">
              Screener figures as of {shortDate(table.screener_as_of)}; the rest from Finnhub.
            </p>
          )}
        </div>
      )}
    </Card>
  )
}
