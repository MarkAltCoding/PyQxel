import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import type { AlternativeData } from '../api/types'
import { AlternativeCard } from './AlternativeCard'

const EMPTY: AlternativeData = {
  symbol: 'KO',
  lobbying_years: [],
  lobbying: [],
  contracts_total: null,
  contract_agencies: [],
  contracts: [],
  patents_count: null,
  patents: [],
  filing_counts: {},
  filings: [],
  as_of: '2026-12-24T12:00:00Z',
  notice: null,
  unknown: [],
}

function show(data: AlternativeData) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(
    async () =>
      new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } }),
  )
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AlternativeCard symbol="KO" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.restoreAllMocks())

it('says a company has none only of what was looked up', async () => {
  show({ ...EMPTY, unknown: ['lobbying', 'contracts', 'patents'] })

  expect(await screen.findByText('No filings in the last 90 days.')).toBeInTheDocument()
  expect(screen.queryByText('No lobbying disclosed since last year.')).not.toBeInTheDocument()
  expect(screen.queryByText('None published in the last year.')).not.toBeInTheDocument()
  expect(screen.getAllByText('Unavailable').length).toBeGreaterThanOrEqual(4)
})

it('says there are none of what was looked up and not found', async () => {
  show(EMPTY)

  expect(await screen.findByText('No lobbying disclosed since last year.')).toBeInTheDocument()
  expect(screen.getByText('None published in the last year.')).toBeInTheDocument()
})
