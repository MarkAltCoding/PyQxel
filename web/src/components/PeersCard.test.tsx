import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { PeerRow, PeerTable } from '../api/types'
import { PeersCard } from './PeersCard'

function row(symbol: string, extra: Partial<PeerRow> = {}): PeerRow {
  return {
    symbol,
    name: `${symbol} Inc.`,
    subject: false,
    reasons: ['finnhub'],
    source: 'finnhub',
    market_cap: null,
    pe_ratio: null,
    price_to_sales: null,
    ev_to_ebitda: null,
    revenue_growth: null,
    earnings_growth: null,
    gross_margin: null,
    operating_margin: null,
    net_margin: null,
    return_on_equity: null,
    return_6m: null,
    return_1y: null,
    volatility: null,
    beta: null,
    ...extra,
  }
}

const TABLE: PeerTable = {
  symbol: 'KO',
  industry: 'Beverages',
  rows: [
    row('KO', { subject: true, reasons: [], market_cap: 3e11, pe_ratio: 25 }),
    row('PEP', { reasons: ['finnhub', 'fmp'], market_cap: 2e11, pe_ratio: 18 }),
    row('CELH', { reasons: ['fmp'], source: 'fmp', market_cap: 8e9 }),
  ],
  screener_as_of: null,
  notice: 'Finnhub could not give the figures of CELH.',
}

beforeEach(() => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(JSON.stringify(TABLE)))
})

afterEach(() => vi.restoreAllMocks())

describe('PeersCard', () => {
  it('shows the stock beside its peers, only the columns some row has', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PeersCard symbol="KO" />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    const table = await screen.findByRole('table')
    const headers = within(table)
      .getAllByRole('columnheader')
      .map((cell) => cell.textContent)
    expect(headers.some((text) => text?.startsWith('P/E'))).toBe(true)
    expect(headers.some((text) => text?.startsWith('Beta'))).toBe(false)
    expect(within(table).getByText('This stock')).toBeTruthy()
    expect(within(table).getAllByText('Named as a competitor')).toHaveLength(2)
    expect(within(table).getByRole('link', { name: 'PEP' }).getAttribute('href')).toBe(
      '/stocks/PEP',
    )
    expect(screen.getByText('Finnhub could not give the figures of CELH.')).toBeTruthy()
  })
})
