import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { expect, it, vi } from 'vitest'
import { getSignals } from '../api/endpoints'
import type { MarketSignals } from '../api/types'
import { SignalsCard } from './SignalsCard'

vi.mock('../api/endpoints', () => ({ getSignals: vi.fn() }))

const SIGNALS: MarketSignals = {
  symbol: 'TSM',
  recommendations: [],
  earnings: [
    {
      period: '2026-09-30',
      year: 2026,
      quarter: 3,
      actual: 29.43,
      estimate: 29.24,
      currency: 'TWD',
    },
  ],
  next_earnings: { date: '2027-01-13', eps_estimate: 33.6, currency: 'TWD' },
  insider_trades: [],
}

function show(signals: MarketSignals) {
  vi.mocked(getSignals).mockResolvedValue(signals)
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <SignalsCard symbol={signals.symbol} currency="USD" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

it('shows a foreign company’s EPS in the currency it is in', async () => {
  show(SIGNALS)

  expect(await screen.findByText('EPS est. NT$33.60')).toBeInTheDocument()
  expect(screen.getByText('Q3 2026: NT$29.43 vs NT$29.24')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Earnings per share (TWD)' })).toBeInTheDocument()
})

it('shows any other company’s EPS in the listing’s currency', async () => {
  show({ ...SIGNALS, symbol: 'KO', next_earnings: { date: '2027-02-09', eps_estimate: 0.56 } })

  expect(await screen.findByText('EPS est. $0.56')).toBeInTheDocument()
})
