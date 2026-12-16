import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider } from './auth/AuthContext'
import { clearProviderKeys, providerKeyHeaders, setProviderKey } from './lib/providerKeys'
import { markSignInStarted, signInStartedRecently } from './auth/pendingSignIn'
import { routes } from './routes'

const native = vi.hoisted(() => ({
  openUrl: vi.fn<(url: string) => Promise<void>>(async () => {}),
  /** Opens the app with a link, as the system browser does once it is listening. */
  openLink: null as ((urls: string[]) => void) | null,
}))
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: native.openUrl }))
vi.mock('@tauri-apps/plugin-deep-link', () => ({
  getCurrent: async () => null,
  onOpenUrl: async (handler: (urls: string[]) => void) => {
    native.openLink = handler
    return () => {
      native.openLink = null
    }
  },
}))

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>
    </QueryClientProvider>,
  )
  return router
}

afterEach(() => vi.restoreAllMocks())

type Route = (init: RequestInit | undefined) => Response | Promise<Response>

/** Answers fetches by path, recording each one; paths without a route get 404. */
function serve(routes: Record<string, Route>) {
  const calls: { path: string; method: string; authorization?: string }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname
    const headers = (init?.headers ?? {}) as Record<string, string>
    calls.push({ path, method: init?.method ?? 'GET', authorization: headers.Authorization })
    const route = routes[path]
    return route ? route(init) : new Response('{}', { status: 404 })
  })
  return calls
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const PROVIDERS = [
  { name: 'github', label: 'GitHub' },
  { name: 'google', label: 'Google' },
]

describe('sign-in', () => {
  it('sends visitors without a key to sign in, then back where they were going', async () => {
    const calls = serve({
      '/api/v1/auth/providers': () => json([]),
      '/api/v1/me': () => json({ email: 'a@b.c' }),
    })
    const router = renderAt('/screener')

    // The page's code loads first, then the visitor without a key is sent to sign in.
    await waitFor(() => expect(router.state.location.pathname).toBe('/signin'), {
      timeout: 5000,
    })
    // The form renders a moment after the address changes, later on a slow machine.
    await userEvent.type(await screen.findByLabelText('API key', {}, { timeout: 5000 }), 'pq_good')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in with key' }))

    await waitFor(() => expect(router.state.location.pathname).toBe('/screener'))
    expect(calls.find((call) => call.path === '/api/v1/me')?.authorization).toBe('Bearer pq_good')
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_good')
  })

  it('keeps the query and section of the page they were going to', async () => {
    serve({
      '/api/v1/auth/providers': () => json([]),
      '/api/v1/me': () => json({ email: 'a@b.c' }),
    })
    const router = renderAt('/backtest?mode=universe&view=code#backtest-form')

    // The page's code loads first, then the visitor without a key is sent to sign in.
    await waitFor(() => expect(router.state.location.pathname).toBe('/signin'), {
      timeout: 5000,
    })
    // The form renders a moment after the address changes, later on a slow machine.
    await userEvent.type(await screen.findByLabelText('API key', {}, { timeout: 5000 }), 'pq_good')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in with key' }))

    // Signing in checks the key, then loads the page's code, before the address changes.
    await waitFor(
      () => {
        const { pathname, search, hash } = router.state.location
        expect(`${pathname}${search}${hash}`).toBe(
          '/backtest?mode=universe&view=code#backtest-form',
        )
      },
      { timeout: 5000 },
    )
  })

  it('explains a rejected key and stays on the sign-in page', async () => {
    serve({
      '/api/v1/auth/providers': () => json([]),
      '/api/v1/me': () => json({ detail: 'Invalid API key.' }, 401),
    })
    const router = renderAt('/')

    await userEvent.type(screen.getByLabelText('API key'), 'pq_bad')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in with key' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid API key.')
    expect(router.state.location.pathname).toBe('/signin')
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
  })

  it('offers GitHub and Google, returning to the page the visitor wanted', async () => {
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    renderAt('/backtest?symbol=SPY#code')

    const github = await screen.findByRole('link', { name: 'Continue with GitHub' })
    const google = screen.getByRole('link', { name: 'Continue with Google' })

    const next = new URLSearchParams({ next: '/backtest?symbol=SPY#code' })
    expect(github).toHaveAttribute('href', `/api/v1/auth/github/start?${next}`)
    expect(google).toHaveAttribute('href', `/api/v1/auth/google/start?${next}`)
    expect(screen.getByText('New here? Signing in creates your account.')).toBeInTheDocument()
  })

  it('finishes a GitHub or Google sign-in from the key it sends back', async () => {
    const calls = serve({
      '/api/v1/auth/providers': () => json(PROVIDERS),
      '/api/v1/me': () => json({ email: 'octo@example.com' }),
    })
    markSignInStarted()
    const router = renderAt('/signin#key=pq_signed_in&next=%2Fbacktest%3Fsymbol%3DSPY')

    await waitFor(() => expect(router.state.location.pathname).toBe('/backtest'))
    expect(router.state.location.search).toBe('?symbol=SPY')
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_signed_in')
    expect(calls.find((call) => call.path === '/api/v1/me')?.authorization).toBe(
      'Bearer pq_signed_in',
    )
    expect(window.location.hash).not.toContain('pq_signed_in')
  })

  it('finishes a sign-in that comes back to a sign-in page already open', async () => {
    serve({
      '/api/v1/auth/providers': () => json(PROVIDERS),
      '/api/v1/me': () => json({ email: 'octo@example.com' }),
    })
    const router = renderAt('/signin')
    // Clicking starts the sign-in in this tab; the test stays on the page instead of leaving.
    const github = await screen.findByRole('link', { name: 'Continue with GitHub' })
    github.addEventListener('click', (event) => event.preventDefault())
    await userEvent.click(github)

    await router.navigate('/signin#key=pq_later&next=%2Fscreener')

    await waitFor(() => expect(router.state.location.pathname).toBe('/screener'))
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_later')
  })

  it('shows why signing in with a provider failed', async () => {
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    markSignInStarted()
    renderAt('/signin#error=Signing+in+with+GitHub+was+canceled.')

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Signing in with GitHub was canceled.',
    )
  })

  it('ignores a key in a link this tab did not start a sign-in for', async () => {
    const calls = serve({
      '/api/v1/auth/providers': () => json(PROVIDERS),
      '/api/v1/me': () => json({ email: 'attacker@example.com' }),
    })
    const router = renderAt('/signin#key=pq_attackers_key&next=%2Fportfolio')

    expect(await screen.findByRole('alert')).toHaveTextContent('was not started in this browser')
    expect(router.state.location.pathname).toBe('/signin')
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
    expect(calls.some((call) => call.authorization === 'Bearer pq_attackers_key')).toBe(false)
  })

  it('does not show a message written into a link', async () => {
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    renderAt('/signin#error=Your+account+is+locked.+Call+555-0100.')

    expect(await screen.findByRole('alert')).toHaveTextContent('was not started in this browser')
    expect(screen.queryByText(/555-0100/)).toBeNull()
  })

  it('does not trust a sign-in started long ago', () => {
    markSignInStarted()
    expect(signInStartedRecently()).toBe(true)
    expect(signInStartedRecently(Date.now() + 16 * 60 * 1000)).toBe(false)
  })

  it('revokes the key on the server when signing out', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_session')
    const calls = serve({
      '/api/v1/auth/providers': () => json(PROVIDERS),
      '/api/v1/auth/signout': () => new Response(null, { status: 204 }),
    })
    const router = renderAt('/settings')

    await userEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(router.state.location.pathname).toBe('/signin')
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
    expect(calls).toContainEqual({
      path: '/api/v1/auth/signout',
      method: 'POST',
      authorization: 'Bearer pq_session',
    })
  })

  it('forgets a key the server no longer accepts, without asking to revoke it', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_revoked')
    const calls = serve({
      '/api/v1/auth/providers': () => json([]),
      '/api/v1/me': () => json({ detail: 'Invalid API key.' }, 401),
    })
    const router = renderAt('/settings')

    await waitFor(() => expect(router.state.location.pathname).toBe('/signin'))
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
    expect(calls.some((call) => call.path === '/api/v1/auth/signout')).toBe(false)
  })

  it('shows the privacy policy without signing in', async () => {
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    const router = renderAt('/privacy')

    expect(await screen.findByRole('heading', { name: 'Privacy Policy' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/privacy')
    expect(screen.getByText(/never sells data/)).toBeInTheDocument()
  })
})

describe('signing in to the native app', () => {
  afterEach(() => {
    delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__
    native.openUrl.mockClear()
  })

  function inTheApp() {
    ;(window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {}
  }

  it('signs in through the system browser and a pyqxel:// link', async () => {
    inTheApp()
    const calls = serve({
      '/api/v1/auth/providers': () => json(PROVIDERS),
      '/api/v1/auth/app/collect': () => json({ key: 'pq_from_app', next: '/portfolio' }),
      '/api/v1/me': () => json({ email: 'octo@example.com' }),
    })
    const router = renderAt('/signin')

    await userEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const ask = screen.getByRole('dialog', { name: 'Sign in with GitHub in your browser?' })
    expect(native.openUrl).not.toHaveBeenCalled()
    await userEvent.click(within(ask).getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText(/Finish signing in with GitHub in your browser/)).toBeVisible()
    const opened = new URL(native.openUrl.mock.lastCall?.[0] ?? '', 'http://localhost')
    expect(opened.pathname).toBe('/api/v1/auth/github/start')
    expect(opened.searchParams.get('app')).toMatch(/^[A-Za-z0-9_-]{43}$/)
    const verifier = JSON.parse(window.localStorage.getItem('pyqxel.appSignIn') ?? '{}').verifier

    await waitFor(() => expect(native.openLink).not.toBeNull())
    native.openLink?.(['pyqxel://signin#code=one-time&next=%2Fportfolio'])

    await waitFor(() => expect(router.state.location.pathname).toBe('/portfolio'))
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_from_app')
    expect(window.localStorage.getItem('pyqxel.appSignIn')).toBeNull()
    const collect = vi
      .mocked(globalThis.fetch)
      .mock.calls.find(([input]) => String(input).endsWith('/api/v1/auth/app/collect'))
    expect(JSON.parse(String(collect?.[1]?.body))).toEqual({ code: 'one-time', verifier })
    expect(calls.find((call) => call.path === '/api/v1/me')?.authorization).toBe(
      'Bearer pq_from_app',
    )
  })

  it('stays in the app when the person cancels leaving for the browser', async () => {
    inTheApp()
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    renderAt('/signin')

    await userEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const ask = screen.getByRole('dialog', { name: 'Sign in with Google in your browser?' })
    await userEvent.click(within(ask).getByRole('button', { name: 'Cancel' }))

    expect(screen.queryByRole('dialog')).toBeNull()
    expect(native.openUrl).not.toHaveBeenCalled()
    expect(window.localStorage.getItem('pyqxel.appSignIn')).toBeNull()
  })

  it('ignores a link when the app is not waiting for a sign-in', async () => {
    inTheApp()
    const calls = serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    const router = renderAt('/signin#code=someone-elses&next=%2Fportfolio')

    expect(await screen.findByRole('alert')).toHaveTextContent('was not started in this app')
    expect(router.state.location.pathname).toBe('/signin')
    expect(calls.some((call) => call.path === '/api/v1/auth/app/collect')).toBe(false)
  })

  it('does not take a key from a link, only a code', async () => {
    inTheApp()
    const calls = serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    window.localStorage.setItem(
      'pyqxel.appSignIn',
      JSON.stringify({ verifier: 'v', started: Date.now() }),
    )
    renderAt('/signin#key=pq_attackers_key')

    await screen.findByRole('button', { name: 'Continue with GitHub' })
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
    expect(calls.some((call) => call.authorization === 'Bearer pq_attackers_key')).toBe(false)
  })
})

describe('the investment advice notice', () => {
  it('asks once, before anything else, to acknowledge that PyQxel is not advice', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    renderAt('/settings')

    const notice = await screen.findByRole('dialog', { name: 'Not Investment Advice' })
    expect(notice).toHaveTextContent('not recommendations to buy, sell, or hold')
    await userEvent.click(within(notice).getByRole('button', { name: 'I understand' }))

    expect(screen.queryByRole('dialog', { name: 'Not Investment Advice' })).toBeNull()
    expect(window.localStorage.getItem('pyqxel.adviceNoticeAccepted')).not.toBeNull()
  })

  it('does not ask again once acknowledged', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    window.localStorage.setItem('pyqxel.adviceNoticeAccepted', '2026-11-05T00:00:00Z')
    serve({ '/api/v1/auth/providers': () => json(PROVIDERS) })
    renderAt('/settings')

    await screen.findByRole('button', { name: 'Sign out' })
    expect(screen.queryByRole('dialog', { name: 'Not Investment Advice' })).toBeNull()
  })
})

describe('deleting the account', () => {
  const ACCOUNT = {
    id: '6f9619ff-8b86-d011-b42d-00c04fc964ff',
    email: 'me@example.com',
    created_at: '2026-10-01T00:00:00Z',
    anthropic: { configured: false, hint: null },
    fmp: { configured: false, hint: null },
    alpha_vantage: { configured: false, hint: null },
    finnhub: { configured: false, hint: null },
    limits: { ai_requests_per_hour: null, ai_requests_per_day: null },
    usage: { last_hour: 0, last_day: 0 },
    rate_limit_per_minute: 120,
    market_data_fallback: false,
    sec_filings: true,
  }

  it('asks for the email, deletes, and signs out', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const calls = serve({
      '/api/v1/me': (init) =>
        init?.method === 'DELETE' ? new Response(null, { status: 204 }) : json(ACCOUNT),
      '/api/v1/auth/signout': () => new Response(null, { status: 204 }),
      '/api/v1/auth/providers': () => json([]),
    })
    const router = renderAt('/settings/account')

    const button = await screen.findByRole('button', { name: 'Delete account' })
    expect(button).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Type me@example.com to confirm/), 'ME@example.com')
    expect(button).toBeEnabled()
    await userEvent.click(button)

    // Nothing is deleted until the warning is confirmed.
    const dialog = await screen.findByRole('alertdialog', { name: 'Delete your account?' })
    expect(dialog).toHaveTextContent('cannot be undone')
    expect(dialog).toHaveTextContent('Your saved backtests')
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete my account' }))

    await waitFor(() => expect(router.state.location.pathname).toBe('/signin'))
    const deletion = calls.find((call) => call.method === 'DELETE')
    expect(deletion).toEqual({
      path: '/api/v1/me',
      method: 'DELETE',
      authorization: 'Bearer pq_mine',
    })
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBeNull()
  })

  it('keeps the account when the warning is canceled', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const calls = serve({
      '/api/v1/me': () => json(ACCOUNT),
      '/api/v1/auth/providers': () => json([]),
    })
    renderAt('/settings/account')

    const button = await screen.findByRole('button', { name: 'Delete account' })
    await userEvent.type(screen.getByLabelText(/Type me@example.com to confirm/), 'me@example.com')
    await userEvent.click(button)
    await screen.findByRole('alertdialog')
    await userEvent.keyboard('{Escape}')

    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
    expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_mine')
  })
})

describe('admin settings', () => {
  const ACCOUNT = {
    id: '6f9619ff-8b86-d011-b42d-00c04fc964ff',
    email: 'me@example.com',
    created_at: '2026-10-01T00:00:00Z',
    anthropic: { configured: false, hint: null },
    fmp: { configured: false, hint: null },
    alpha_vantage: { configured: false, hint: null },
    finnhub: { configured: false, hint: null },
    limits: { ai_requests_per_hour: null, ai_requests_per_day: null },
    usage: { last_hour: 0, last_day: 0 },
    rate_limit_per_minute: 120,
    market_data_fallback: false,
    sec_filings: true,
  }

  it('are hidden when the server sends none', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    serve({ '/api/v1/me': () => json(ACCOUNT) })
    renderAt('/settings/billing')

    expect(await screen.findByRole('heading', { name: 'AI Spending Limits' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Admin Settings' })).toBeNull()
  })

  it('move a link to a card, or Stripe’s return, to the tab that holds it', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    serve({ '/api/v1/me': () => json(ACCOUNT) })
    const router = renderAt('/settings?billing=canceled#billing')

    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/billing'))
    expect(router.state.location.search).toBe('?billing=canceled')
    expect(router.state.location.hash).toBe('#billing')

    await router.navigate('/settings#delete-account')
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/account'))
    expect(await screen.findByRole('heading', { name: 'Delete Account' })).toBeInTheDocument()
  })

  const ADMIN = {
    // Still sent, always false, for released apps' admin cards; this one shows no switch.
    yfinance_fallback: false,
    yfinance_fallback_from_server: false,
    restricted_sources: true,
    own_restricted_sources: false,
    style_factors: true,
    restricted_source_uses: ["Ken French's data library: factor models"],
  }

  it('turn a source on for the admin alone, with no yfinance switch', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const settings = { ...ADMIN, restricted_sources: false }
    const admin = { ...ACCOUNT, admin: settings }
    const sent: unknown[] = []
    const calls = serve({
      '/api/v1/me': () => json(admin),
      '/api/v1/me/admin': (init) => {
        sent.push(JSON.parse(String(init?.body)))
        return json({ ...admin, admin: { ...settings, own_restricted_sources: true } })
      },
    })
    renderAt('/settings/billing')

    const mine = await screen.findByRole('checkbox', { name: /for my own requests/ })
    expect(screen.queryByText(/yfinance/)).toBeNull()
    expect(mine).not.toBeChecked()
    await userEvent.click(mine)

    await waitFor(() => expect(mine).toBeChecked())
    expect(sent).toEqual([{ own_restricted_sources: true }])
    expect(calls.find((call) => call.path === '/api/v1/me/admin')).toEqual({
      path: '/api/v1/me/admin',
      method: 'PUT',
      authorization: 'Bearer pq_mine',
    })
  })

  it('turn off the sources a paid product may not use, for every account', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const admin = { ...ACCOUNT, admin: ADMIN }
    const sent: unknown[] = []
    serve({
      '/api/v1/me': () => json(admin),
      '/api/v1/me/admin': (init) => {
        sent.push(JSON.parse(String(init?.body)))
        return json({ ...admin, admin: { ...ADMIN, restricted_sources: false } })
      },
    })
    renderAt('/settings/billing')

    const sources = await screen.findByRole('checkbox', {
      name: /not cleared for a paid product, for every account/,
    })
    expect(sources).toBeChecked()
    expect(screen.getByText(/Ken French's data library/)).toBeInTheDocument()
    await userEvent.click(sources)

    await waitFor(() => expect(sources).not.toBeChecked())
    expect(sent).toEqual([{ restricted_sources: false }])
  })

  it('keep the sources a paid product may not use for the admin alone', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const off = { ...ADMIN, restricted_sources: false }
    const admin = { ...ACCOUNT, admin: off }
    const sent: unknown[] = []
    serve({
      '/api/v1/me': () => json(admin),
      '/api/v1/me/admin': (init) => {
        sent.push(JSON.parse(String(init?.body)))
        return json({ ...admin, admin: { ...off, own_restricted_sources: true } })
      },
    })
    renderAt('/settings/billing')

    const mine = await screen.findByRole('checkbox', {
      name: /not cleared for a paid product, for my own requests/,
    })
    expect(mine).not.toBeChecked()
    await userEvent.click(mine)

    await waitFor(() => expect(mine).toBeChecked())
    expect(sent).toEqual([{ own_restricted_sources: true }])
  })

  it('turn the rough ETF estimates of size, value, and momentum off', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const admin = { ...ACCOUNT, admin: ADMIN }
    const sent: unknown[] = []
    serve({
      '/api/v1/me': () => json(admin),
      '/api/v1/me/admin': (init) => {
        sent.push(JSON.parse(String(init?.body)))
        return json({ ...admin, admin: { ...ADMIN, style_factors: false } })
      },
    })
    renderAt('/settings/billing')

    const models = await screen.findByRole('checkbox', { name: /size, value, and momentum/ })
    expect(models).toBeChecked()
    await userEvent.click(models)

    await waitFor(() => expect(models).not.toBeChecked())
    expect(sent).toEqual([{ style_factors: false }])
  })
})

describe('provider keys', () => {
  const ACCOUNT = {
    id: '6f9619ff-8b86-d011-b42d-00c04fc964ff',
    email: 'me@example.com',
    created_at: '2026-10-01T00:00:00Z',
    anthropic: { configured: false, hint: null },
    fmp: { configured: false, hint: null },
    alpha_vantage: { configured: false, hint: null },
    finnhub: { configured: false, hint: null },
    limits: { ai_requests_per_hour: null, ai_requests_per_day: null },
    usage: { last_hour: 0, last_day: 0 },
    rate_limit_per_minute: 120,
    market_data_fallback: false,
    sec_filings: true,
  }

  afterEach(() => clearProviderKeys())

  /** Answers /me as the server does: reporting the keys the request carried. */
  const me = (init: RequestInit | undefined) => {
    const headers = (init?.headers ?? {}) as Record<string, string>
    const fmp = headers['X-FMP-Key']
    return json({
      ...ACCOUNT,
      fmp: fmp ? { configured: true, hint: `…${fmp.slice(-4)}` } : ACCOUNT.fmp,
    })
  }

  it('are kept in this browser and sent with requests, never stored on the server', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    const calls = serve({ '/api/v1/me': me })
    renderAt('/settings')

    const input = await screen.findByLabelText('Financial Modeling Prep API key')
    await userEvent.type(input, 'fmp-secret-5678')
    const form = input.closest('form') as HTMLFormElement
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))

    expect(await within(form).findByText(/In this browser · ends …5678/)).toBeInTheDocument()
    // Renewing the sign-in key is the one post, and it carries no provider key.
    const sent = calls.filter((call) => call.path !== '/api/v1/auth/renew')
    expect(sent.every((call) => call.method === 'GET')).toBe(true)
    expect(window.localStorage.getItem('pyqxel.providerKeys')).toContain('fmp-secret-5678')
  })

  it('renews a sign-in key in use, keeping it where the old one was', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_old')
    const calls = serve({
      '/api/v1/me': me,
      '/api/v1/auth/renew': () => json({ key: 'pq_new' }),
    })
    renderAt('/settings')

    await waitFor(() => expect(window.localStorage.getItem('pyqxel.apiKey')).toBe('pq_new'))
    expect(calls.find((call) => call.path === '/api/v1/auth/renew')?.authorization).toBe(
      'Bearer pq_old',
    )
  })

  it('are forgotten on signing out', async () => {
    window.localStorage.setItem('pyqxel.apiKey', 'pq_mine')
    setProviderKey('fmp', 'fmp-secret-5678')
    serve({
      '/api/v1/me': me,
      '/api/v1/auth/signout': () => new Response(null, { status: 204 }),
      '/api/v1/auth/providers': () => json([]),
    })
    renderAt('/settings')

    await userEvent.click(await screen.findByRole('button', { name: /Sign out/ }))

    await waitFor(() => expect(window.localStorage.getItem('pyqxel.providerKeys')).toBeNull())
    expect(providerKeyHeaders()).toEqual({})
  })
})
