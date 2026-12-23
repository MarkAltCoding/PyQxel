import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { BackgroundPicksStatus } from '../api/types'
import { BackgroundPicksNotice } from './BackgroundPicks'

function waiting(kind: 'picks' | 'prompt'): BackgroundPicksStatus {
  return {
    available: true,
    state: 'waiting',
    kind,
    created_at: '2026-12-23T01:00:00Z',
    estimated_seconds: 73 * 60,
  }
}

function show(status: BackgroundPicksStatus) {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    new Response(JSON.stringify(status), { headers: { 'Content-Type': 'application/json' } }),
  )
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BackgroundPicksNotice onOpen={() => {}} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.restoreAllMocks())

describe('BackgroundPicksNotice', () => {
  it.each([
    ['prompt', /Your prompt with all the data is waiting to start/],
    ['picks', /Your picks with all the data are waiting to start/],
  ] as const)('says how long a waiting %s should take', async (kind, start) => {
    show(waiting(kind))

    const line = await screen.findByText(start)
    expect(line.textContent).toMatch(
      /usually within a few minutes, and should take about 73 minutes\. You may close PyQxel meanwhile\./,
    )
  })
})
