import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DONT_ASK_KEY, OFFER_KEY, offerTwoFactor } from '../lib/twoFactorPrompt'
import { TwoFactorPrompt } from './TwoFactorPrompt'

const status = (enabled: boolean) =>
  new Response(JSON.stringify({ available: true, enabled, recovery_codes_left: 0 }), {
    headers: { 'Content-Type': 'application/json' },
  })

function show(enabled = false) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () => status(enabled))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TwoFactorPrompt />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.restoreAllMocks())

describe('the two-factor prompt', () => {
  it('asks once after a sign-in, and Not now waits for the next one', async () => {
    offerTwoFactor()
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Not now' }))
    expect(screen.queryByText(/Protect your account/)).not.toBeInTheDocument()
    expect(window.localStorage.getItem(OFFER_KEY)).toBeNull()
    expect(window.localStorage.getItem(DONT_ASK_KEY)).toBeNull()
  })

  it('stops asking for good with Don’t ask again', async () => {
    offerTwoFactor()
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Don’t ask again' }))
    expect(window.localStorage.getItem(DONT_ASK_KEY)).toContain('1')
  })

  it('says nothing to an account that has it, or without a sign-in', async () => {
    show(true)
    expect(screen.queryByText(/Protect your account/)).not.toBeInTheDocument()
    offerTwoFactor()
    show(true)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByText(/Protect your account/)).not.toBeInTheDocument()
  })
})
