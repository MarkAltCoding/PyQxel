import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { BillingStatus } from '../api/types'
import { BillingCard } from './BillingCard'

const STATUS: BillingStatus = {
  enabled: true,
  exempt: false,
  credit_usd: 4.5,
  subscription: null,
  can_refresh: true,
  next_refresh_usd: 0.04,
  can_make_scheduled_picks: true,
  scheduled_picks_usd: 0.02,
  last_30_days_usd: 0.9,
  last_30_days_runs: 30,
  entries: [
    {
      kind: 'usage',
      credit_usd: -0.012,
      subscription_usd: 0,
      created_at: '2026-11-09T06:00:00Z',
    },
    { kind: 'top_up', credit_usd: 5, subscription_usd: 0, created_at: '2026-11-01T12:00:00Z' },
  ],
  min_top_up_cents: 500,
  max_top_up_cents: 50000,
  card_fee_cents: 30,
  card_fee_rate: 0.029,
  billing_fee_rate: 0.007,
  international_fee_rate: 0.015,
  dispute_fee_cents: 1500,
  min_charge_cents: 50,
  auto_top_up: {
    enabled: false,
    card: null,
    below_usd: 2,
    amount_usd: 10,
    last_at: null,
    error: null,
  },
  subscriptions_offered: false,
}

afterEach(() => vi.restoreAllMocks())

function renderCard(route = '/settings') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <BillingCard />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function answer(status: Partial<BillingStatus>, link = 'https://checkout.stripe.com/c/pay/cs') {
  return vi
    .spyOn(globalThis, 'fetch')
    .mockImplementation(async (_url, init) =>
      init?.method === 'POST'
        ? new Response(JSON.stringify({ url: link }))
        : new Response(JSON.stringify({ ...STATUS, ...status })),
    )
}

describe('BillingCard', () => {
  it('shows nothing on a server that does not bill', async () => {
    const fetch = answer({ enabled: false })
    const { container } = renderCard()

    await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the credit, recent cost, and history', async () => {
    answer({})
    renderCard()

    expect(await screen.findByText('$4.50')).toBeInTheDocument()
    expect(screen.getByText(/about 150 days at your recent pace/i)).toBeInTheDocument()
    expect(screen.getByText('Nightly refresh')).toBeInTheDocument()
    expect(screen.getByText('-$0.012 credit')).toBeInTheDocument()
  })

  it('sends the chosen amount to Stripe and opens its page', async () => {
    const fetch = answer({})
    const assign = vi.fn()
    vi.spyOn(window, 'location', 'get').mockReturnValue({
      ...window.location,
      assign,
    } as Location)
    renderCard()

    await userEvent.click(await screen.findByRole('button', { name: '$20' }))
    await userEvent.click(
      screen.getByRole('button', { name: /pay \$20\.91 for \$20\.00 of credit/i }),
    )

    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://checkout.stripe.com/c/pay/cs'))
    const post = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
    expect(String(post?.[0])).toMatch(/\/me\/billing\/top-up$/)
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ amount_cents: 2000, save_card: false })
  })

  it('says that Claude’s work is billed by Anthropic, not PyQxel', async () => {
    answer({})
    renderCard()

    expect(await screen.findByText(/charged by Anthropic, not PyQxel/i)).toBeInTheDocument()
  })

  it('warns when the credit does not cover the next refresh', async () => {
    answer({ credit_usd: 0.01, can_refresh: false, next_refresh_usd: 0.04 })
    renderCard()

    expect(
      await screen.findByText(/expected to cost up to 4¢ .* more than your 1¢ of credit/i),
    ).toBeInTheDocument()
  })

  it('thanks the user back from Stripe', async () => {
    answer({})
    renderCard('/settings?billing=paid')

    expect(await screen.findByText(/your credit appears here/i)).toBeInTheDocument()
  })

  it('explains a payment from the EU turned away, and offers no other', async () => {
    answer({ closed_country: 'DE' })
    renderCard('/settings?billing=paid')

    expect(
      await screen.findByText(/your payment from germany was turned away/i),
    ).toBeInTheDocument()
    expect(screen.queryByText(/your credit appears here/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /of credit/i })).not.toBeInTheDocument()
  })

  it('saves the card for automatic top-ups when asked', async () => {
    const fetch = answer({})
    vi.spyOn(window, 'location', 'get').mockReturnValue({
      ...window.location,
      assign: vi.fn(),
    } as Location)
    renderCard()

    await userEvent.click(await screen.findByRole('checkbox', { name: /top up automatically/i }))
    await userEvent.click(screen.getByRole('button', { name: /of credit/i }))

    await waitFor(() =>
      expect(fetch.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true),
    )
    const post = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ amount_cents: 1000, save_card: true })
    expect(screen.queryByRole('button', { name: /subscribe/i })).not.toBeInTheDocument()
  })

  it('changes automatic top-ups on a saved card, and shows why one failed', async () => {
    const fetch = answer({
      auto_top_up: {
        enabled: false,
        card: 'Visa ending in 4242',
        below_usd: 2,
        amount_usd: 10,
        last_at: null,
        error: 'The card was declined.',
      },
    })
    renderCard()

    expect(await screen.findByText('The card was declined.')).toBeInTheDocument()
    expect(screen.getByText(/with your Visa ending in 4242/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))

    await waitFor(() =>
      expect(fetch.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true),
    )
    const put = fetch.mock.calls.find(([, init]) => init?.method === 'PUT')
    expect(String(put?.[0])).toMatch(/\/me\/billing\/auto-top-up$/)
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      enabled: true,
      below_cents: 200,
      amount_cents: 1000,
    })
  })
})
