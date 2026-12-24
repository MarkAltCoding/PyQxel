import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import { LinkedAccountsCard } from './LinkedAccountsCard'

const GITHUB = {
  id: '11111111-1111-4111-8111-111111111111',
  provider: 'github',
  label: 'GitHub',
  email: 'me@example.com',
  linked_at: '2026-12-01T00:00:00Z',
  removed: false,
  removable: true,
}

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } })

afterEach(() => vi.restoreAllMocks())

function show(account: typeof GITHUB, twoFactor: boolean) {
  const sent: { path: string; body: unknown }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (init?.method === 'POST') {
      sent.push({ path, body: JSON.parse(String(init.body)) })
      return json({ accounts: [{ ...account, removed: true }], password_offered: true })
    }
    return path.endsWith('/two-factor')
      ? json({ enabled: twoFactor, recovery_codes_left: 8 })
      : json({ accounts: [account], password_offered: true })
  })
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <LinkedAccountsCard />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return sent
}

it('removes an account with a code, and then offers to allow it again', async () => {
  const sent = show(GITHUB, true)

  await userEvent.click(await screen.findByRole('button', { name: /^Remove GitHub, me@/ }))
  await userEvent.type(await screen.findByLabelText(/authenticator app/), '123456')
  await userEvent.click(screen.getByRole('button', { name: 'Remove GitHub' }))

  expect(await screen.findByRole('button', { name: /^Allow GitHub/ })).toBeInTheDocument()
  expect(sent).toEqual([
    { path: `/api/v1/me/linked-accounts/${GITHUB.id}/remove`, body: { code: '123456' } },
  ])
})

it('keeps the only way to sign in, and says how to add another', async () => {
  show({ ...GITHUB, removable: false }, false)

  await waitFor(() => expect(screen.getByRole('button', { name: /^Remove/ })).toBeDisabled())
  expect(screen.getByText(/only way to sign in/)).toBeInTheDocument()
})
