import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../auth/AuthContext'
import { RecoverPage } from './RecoverPage'
import { SetPasswordPage } from './SetPasswordPage'
import { SignInPage } from './SignInPage'

let calls: { path: string; body: unknown }[]
let answers: Record<string, () => Response>

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

beforeEach(() => {
  calls = []
  answers = {
    '/api/v1/auth/providers': () => json([{ name: 'github', label: 'GitHub' }]),
    '/api/v1/auth/password': () => json({ available: true, min_length: 12 }),
    '/api/v1/me': () => json({ email: 'me@example.com' }),
  }
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    calls.push({ path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null })
    return (answers[url.pathname] ?? (() => json({ detail: 'Not found' }, 404)))()
  })
})

afterEach(() => vi.restoreAllMocks())

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/signin" element={<SignInPage />} />
            <Route path="/signin/password" element={<SetPasswordPage />} />
            <Route path="/signin/recover" element={<RecoverPage />} />
            <Route path="/" element={<p>Home page</p>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  )
}

describe('signing in with an email and password', () => {
  it('signs in and keeps the key', async () => {
    answers['/api/v1/auth/password/sign-in'] = () =>
      json({ key: 'pq_from_password', email: 'me@example.com' })
    renderAt('/signin')

    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByText('Home page')).toBeInTheDocument()
    expect(calls.find((call) => call.path.endsWith('/sign-in'))?.body).toEqual({
      email: 'me@example.com',
      password: 'correct horse battery',
      app: false,
      two_factor: true,
    })
    expect(window.localStorage.getItem('pyqxel.apiKey')).toContain('pq_from_password')
  })

  it('explains a refused password', async () => {
    answers['/api/v1/auth/password/sign-in'] = () =>
      json({ detail: 'That email and password do not match an account.' }, 401)
    renderAt('/signin')

    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByText(/do not match an account/)).toBeInTheDocument()
  })

  it('makes an account by asking for a link', async () => {
    answers['/api/v1/auth/password/link'] = () =>
      json({ message: 'We sent a link to new@example.com.' }, 202)
    renderAt('/signin')

    await userEvent.click(await screen.findByRole('button', { name: 'Make an account' }))
    await userEvent.type(screen.getByLabelText('Email'), 'new@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Email me a link' }))

    expect(await screen.findByText('We sent a link to new@example.com.')).toBeInTheDocument()
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
  })

  it('hides the email form when the server cannot send email', async () => {
    answers['/api/v1/auth/password'] = () => json({ available: false, min_length: 12 })
    renderAt('/signin')

    expect(await screen.findByText('Continue with GitHub')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Forgot password?' })).not.toBeInTheDocument()
  })
})

describe('the page an emailed link opens', () => {
  it('names the account, sets the password, and signs in', async () => {
    answers['/api/v1/auth/password/check'] = () => json({ email: 'new@example.com' })
    answers['/api/v1/auth/password/set'] = () =>
      json({ key: 'pq_from_link', email: 'new@example.com' })
    window.location.hash = '#token=the-emailed-token-value'
    renderAt('/signin/password')

    expect(await screen.findByText('new@example.com')).toBeInTheDocument()
    expect(window.location.hash).toBe('')
    const first = screen.getByLabelText(/^New password/)
    const second = screen.getByLabelText(/^Type it again/)
    await userEvent.type(first, 'a long enough password')
    await userEvent.type(second, 'a long enough passwor')
    expect(screen.getByText(/not the same yet/)).toBeInTheDocument()
    await userEvent.type(second, 'd')
    await userEvent.click(screen.getByRole('button', { name: 'Save password and sign in' }))

    expect(await screen.findByText('Home page')).toBeInTheDocument()
    expect(calls.find((call) => call.path.endsWith('/set'))?.body).toEqual({
      token: 'the-emailed-token-value',
      password: 'a long enough password',
      sign_out_everywhere: false,
    })
  })

  it('offers to sign out everywhere when the address already has an account', async () => {
    answers['/api/v1/auth/password/check'] = () =>
      json({ email: 'me@example.com', has_account: true })
    answers['/api/v1/auth/password/set'] = () =>
      json({ key: null, email: 'me@example.com', two_factor_token: 't'.repeat(40) })
    window.location.hash = '#token=the-emailed-token-value'
    renderAt('/signin/password')

    await userEvent.click(await screen.findByRole('checkbox', { name: /^Sign out everywhere/ }))
    await userEvent.type(screen.getByLabelText(/^New password/), 'a long enough password')
    await userEvent.type(screen.getByLabelText(/^Type it again/), 'a long enough password')
    await userEvent.click(screen.getByRole('button', { name: 'Save password and sign in' }))

    expect(await screen.findByText(/takes effect once you enter a code/)).toBeInTheDocument()
    expect(calls.find((call) => call.path.endsWith('/set'))?.body).toMatchObject({
      sign_out_everywhere: true,
    })
  })

  it('says what to do without a working link', async () => {
    answers['/api/v1/auth/password/check'] = () =>
      json({ detail: 'That link has expired or was already used. Ask for a new one.' }, 400)
    window.location.hash = '#token=old-token-value-old-token'
    renderAt('/signin/password')

    expect(await screen.findByText(/expired or was already used/)).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByRole('link', { name: 'Back to sign in' })).toBeInTheDocument(),
    )
  })
})

describe('two-factor sign-in', () => {
  it('asks for a code after a right password, then signs in', async () => {
    answers['/api/v1/auth/password/sign-in'] = () =>
      json({ key: null, email: 'me@example.com', two_factor_token: 't'.repeat(40) })
    answers['/api/v1/auth/two-factor'] = () =>
      json({ key: 'pq_after_code', email: 'me@example.com', next: '/', app_link: null })
    renderAt('/signin')

    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await userEvent.type(await screen.findByLabelText('Code'), '123456')
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByText('Home page')).toBeInTheDocument()
    expect(calls.find((call) => call.path === '/api/v1/auth/two-factor')?.body).toEqual({
      token: 't'.repeat(40),
      code: '123456',
    })
    expect(window.localStorage.getItem('pyqxel.apiKey')).toContain('pq_after_code')
  })

  it('takes a recovery code instead, and explains a wrong one', async () => {
    answers['/api/v1/auth/two-factor'] = () =>
      json({ detail: 'That code is not right, or was already used.' }, 400)
    renderAt(`/signin#two_factor=${'t'.repeat(40)}&next=%2F`)

    await userEvent.click(await screen.findByRole('button', { name: 'Use a recovery code' }))
    await userEvent.type(screen.getByLabelText('Recovery code'), 'abcd-efgh-jkmn-pqrs')
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByText(/not right/)).toBeInTheDocument()
  })

  it('finishes a sign-in GitHub sent back with a token', async () => {
    answers['/api/v1/auth/two-factor'] = () =>
      json({ key: 'pq_github', email: 'me@example.com', next: '/', app_link: null })
    renderAt(`/signin#two_factor=${'g'.repeat(40)}&next=%2F`)

    await userEvent.type(await screen.findByLabelText('Code'), '654321')
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByText('Home page')).toBeInTheDocument()
    expect(window.localStorage.getItem('pyqxel.apiKey')).toContain('pq_github')
  })

  it('shows a new set after the last recovery code, then signs in', async () => {
    answers['/api/v1/auth/two-factor'] = () =>
      json({
        key: 'pq_last_code',
        email: 'me@example.com',
        next: '/',
        app_link: null,
        recovery_codes_left: 10,
        recovery_codes: ['aaaa-bbbb-cccc-dddd', 'eeee-ffff-gggg-hhhh'],
      })
    renderAt(`/signin#two_factor=${'r'.repeat(40)}&next=%2F`)

    await userEvent.click(await screen.findByRole('button', { name: 'Use a recovery code' }))
    await userEvent.type(screen.getByLabelText('Recovery code'), 'abcd-efgh-jkmn-pqrs')
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByText(/That was your last recovery code/)).toBeInTheDocument()
    expect(screen.queryByText('Home page')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Reveal codes' }))
    expect(screen.getByText('aaaa-bbbb-cccc-dddd')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'I saved them' }))
    expect(await screen.findByText('Home page')).toBeInTheDocument()
  })

  it('asks for a recovery email when the phone and codes are lost', async () => {
    answers['/api/v1/auth/two-factor/recovery'] = () =>
      json({ message: 'We emailed me@example.com.', ready_at: '2026-12-05T12:00:00Z' }, 202)
    renderAt(`/signin#two_factor=${'l'.repeat(40)}&next=%2F`)

    await userEvent.click(await screen.findByRole('button', { name: 'Use a recovery code' }))
    await userEvent.click(
      screen.getByRole('button', { name: 'Turn off two-factor sign-in by email' }),
    )

    expect(await screen.findByText('We emailed me@example.com.')).toBeInTheDocument()
    expect(calls.find((call) => call.path.endsWith('/recovery'))?.body).toEqual({
      token: 'l'.repeat(40),
    })
  })

  it('turns two-factor off from the emailed link only when clicked', async () => {
    answers['/api/v1/auth/two-factor/recovery/finish'] = () =>
      json({ message: 'Two-factor sign-in is off.' })
    window.location.hash = `#token=${'f'.repeat(40)}`
    renderAt('/signin/recover')

    const button = await screen.findByRole('button', { name: 'Turn off two-factor sign-in' })
    expect(calls.some((call) => call.path.endsWith('/finish'))).toBe(false)
    await userEvent.click(button)
    expect(await screen.findByText('Two-factor sign-in is off.')).toBeInTheDocument()
  })
})
