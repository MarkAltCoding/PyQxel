import { MemoryRouter, Route, Routes } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { clearProviderKeys, setProviderKey } from '../lib/providerKeys'
import { PicksPage } from './PicksPage'

vi.mock('../charts/EChart', () => ({
  EChart: ({ label }: { label: string }) => <div role="img" aria-label={label} />,
}))

const picks = (headline: string, overrides: Record<string, unknown> = {}) => ({
  id: '6f9619ff-8b86-d011-b42d-00c04fc964ff',
  report: {
    headline,
    market_view: 'Leadership is narrow.',
    approach: 'Weighted by conviction.',
    picks: [
      {
        symbol: 'NVDA',
        name: 'NVIDIA Corporation',
        kind: 'stock',
        conviction: 'high',
        weight: 0.6,
        thesis: 'Revenue grew 60% with wide margins.',
        risk: 'A slowdown in data center spending.',
        entry: 'Buy at market.',
        exit: 'Look again after earnings.',
      },
      {
        symbol: 'BND',
        name: 'Total Bond Market ETF',
        kind: 'etf',
        conviction: 'medium',
        weight: 0.4,
        thesis: 'Steadies the rest.',
        risk: 'Rising rates.',
        entry: 'Buy at market.',
        exit: 'Hold to the end of the period.',
      },
    ],
    passed_over: ['TSLA: priced for more than it delivers.'],
    considerations: ['Short-term gains are taxed as income.'],
    data_limitations: ['No news.'],
  },
  securities: [
    {
      symbol: 'NVDA',
      name: 'NVIDIA Corporation',
      exchange: 'Nasdaq',
      asset_type: 'stock',
      market_cap_source: 'provider',
      price: 140,
      market_cap: 3.4e12,
      avg_dollar_volume: 3e10,
      pe_ratio: 52.3,
      revenue_growth: 0.6,
      volatility: 0.48,
    },
  ],
  context: {
    profile: { horizon: { years: 1, months: 0, weeks: 0 }, amount: 10000, risk_tolerance: null },
    horizon: '1 year',
    horizon_weeks: 52.2,
    today: '2026-11-13',
    universe: { securities: 5200, own: true, prices_as_of: '2026-11-12', has_etfs: true },
    candidates: [{ symbol: 'NVDA' }, { symbol: 'TSLA' }],
    web_research: null,
  },
  model: 'claude-opus-5-5',
  generated_at: '2026-11-13T12:00:00Z',
  cached: true,
  disclaimer: 'No pick is a promise.',
  ...overrides,
})

type Route = (init: RequestInit | undefined, url: URL) => Response

/** Answers fetches by method and path; a path without a route is an empty 404. */
function serve(routes: Record<string, Route>) {
  const calls: { key: string; body: unknown }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    const key = `${init?.method ?? 'GET'} ${url.pathname}`
    calls.push({ key, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const route = routes[key]
    return route ? route(init, url) : new Response('{"detail":"Not found."}', { status: 404 })
  })
  return calls
}

const json = (body: unknown) => new Response(JSON.stringify(body))
const STATUS = {
  'GET /api/v1/screener/status': () => json({ stocks: 5200, own: true }),
  'GET /api/v1/me/picks-schedule': () => json({ available: true, enabled: false }),
  'GET /api/v1/portfolio/portfolios': () => json({ portfolios: [] }),
  'GET /api/v1/picks/performance': () =>
    json({ benchmark: 'SPY', benchmark_name: 'S&P 500 (SPY)', items: [] }),
}

/** The page at one of its tabs: /picks (Your Picks) or /picks/new (Make New Picks). */
function renderPage(path = '/picks') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/picks" element={<PicksPage />}>
            <Route index />
            <Route path="new" />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => setProviderKey('anthropic', 'sk-ant-test'))
afterEach(() => {
  vi.restoreAllMocks()
  clearProviderKeys()
})

describe('PicksPage', () => {
  it('says which weights the limits on a recurring list cut', async () => {
    const notice =
      'PyQxel cut NVDA from 60% to 15% to keep the list within the limits for a moderate ' +
      'profile, and spread the rest over the other picks.'
    const latest = picks('Held within limits.')
    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () =>
        json({ ...latest, report: { ...latest.report, limits_notice: notice } }),
      'GET /api/v1/picks': () => json({ items: [] }),
    })
    renderPage()

    expect(await screen.findByText('Held within limits.')).toBeInTheDocument()
    expect(screen.getByText(notice)).toBeInTheDocument()
  })

  it('shows the latest picks with their weights, reasons, and the screener’s figures', async () => {
    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () => json(picks('Quality with momentum.')),
      'GET /api/v1/picks': () => json({ items: [] }),
    })
    renderPage()

    expect(await screen.findByText('Quality with momentum.')).toBeInTheDocument()
    // The picks are the list's own items; each holds a smaller list of its figures.
    const [first, second] = Array.from(
      screen
        .getByRole('tabpanel', { name: 'Picks' })
        .querySelectorAll<HTMLElement>('.pick-list > li'),
    )
    expect(within(first!).getByRole('link', { name: 'NVDA' })).toHaveAttribute(
      'href',
      '/stocks/NVDA',
    )
    expect(within(first!).getByText('High conviction')).toBeInTheDocument()
    expect(within(first!).getByText('60%')).toBeInTheDocument()
    expect(within(first!).getByText('· about $6,000')).toBeInTheDocument()
    expect(within(first!).getByText('Revenue grew 60% with wide margins.')).toBeInTheDocument()
    expect(within(first!).getByText('52.3')).toBeInTheDocument()
    expect(within(first!).getByText('+60.0%')).toBeInTheDocument()
    // A pick outside the screener has no figures, and says why.
    expect(within(second!).getByText(/Not in your screener/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Show in the screener' })).toHaveAttribute(
      'href',
      '/screener?picks=latest',
    )
    expect(
      screen.getByText(/a saved copy of the same request, not billed again/),
    ).toBeInTheDocument()

    await userEvent.click(screen.getByRole('tab', { name: /Passed over/ }))
    expect(screen.getByText('TSLA: priced for more than it delivers.')).toBeInTheDocument()
  })

  it('says a list was written outside the app, and never that it is a copy or cost nothing', async () => {
    const outside = {
      ...picks('From claude.ai.'),
      model: 'Claude Opus 5.6 (outside the app)',
      usage: { calls: [], dollars: 0 },
    }
    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () => json(outside),
      'GET /api/v1/picks': () => json({ items: [] }),
    })
    const page = renderPage()
    const footer = await screen.findByText(/^Written by Claude Opus 5\.6/)
    expect(footer).toHaveTextContent('(outside the app)')
    expect(footer).not.toHaveTextContent(/saved copy|cost/)
    expect(screen.getByText(/written outside the app/)).toBeInTheDocument()
    expect(screen.queryByText(/without a web search/)).not.toBeInTheDocument()
    page.unmount()

    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () => json({ ...outside, usage: { calls: [], dollars: 1.2 } }),
      'GET /api/v1/picks': () => json({ items: [] }),
    })
    renderPage()
    expect(await screen.findByText(/^Written by Claude Opus 5\.6/)).toHaveTextContent(
      'cost about $1.20 on your key, for its articles',
    )
  })

  it('asks for picks with the holding period, profile, and web search chosen', async () => {
    const calls = serve({
      ...STATUS,
      'GET /api/v1/picks': () => json({ items: [] }),
      'POST /api/v1/picks/stream': () =>
        new Response(
          `event: search\ndata: {"query":"fed rates"}\n\n` +
            `event: result\ndata: ${JSON.stringify(picks('Two-week momentum.', { cached: false }))}\n\n`,
        ),
    })
    renderPage('/picks/new')

    await userEvent.click(await screen.findByRole('button', { name: '1 week' }))
    await userEvent.clear(screen.getByRole('spinbutton', { name: 'Hold for, weeks' }))
    await userEvent.type(screen.getByRole('spinbutton', { name: 'Hold for, weeks' }), '2')
    await userEvent.type(screen.getByRole('spinbutton', { name: 'Hold for, months' }), '1')
    await userEvent.click(screen.getByRole('button', { name: 'Aggressive' }))
    await userEvent.type(screen.getByRole('spinbutton', { name: /Amount to invest/ }), '2500')
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Pick from' }), 'stock')
    await userEvent.type(screen.getByRole('textbox', { name: 'Anything else' }), 'no banks')
    const web = screen.getByRole('checkbox', { name: /Let Claude search the web/ })
    expect(web).toBeChecked() // On until the person turns it off.
    await userEvent.click(web)
    await userEvent.click(screen.getByRole('button', { name: 'Get Claude’s Picks' }))

    expect(await screen.findByText('Two-week momentum.')).toBeInTheDocument()
    expect(calls.find((call) => call.key === 'POST /api/v1/picks/stream')?.body).toEqual({
      profile: {
        horizon: { years: 0, months: 1, weeks: 2 },
        risk_tolerance: 'aggressive',
        amount: 2500,
        weights: 'ideal',
        sizing: null,
        skip_small_trades: false,
        asset_types: ['stock'],
        notes: 'no banks',
        sell_at_end: true,
        recurring: false,
      },
      web_search: false,
      wait_seconds: 300,
      holdings_portfolios: [],
      added_symbols: [],
      added_first: true,
      rebuild: false,
      cash_available: 0,
      untaxed_account: false,
      untaxed_portfolios: [],
      extra_context: null,
      refresh: false,
      whole_screener: false,
      shortlist_size: 300,
    })
    // The answers are kept for next time.
    expect(JSON.parse(window.localStorage.getItem('pyqxel.picksProfile')!)).toMatchObject({
      months: '1',
      weeks: '2',
      risk: 'aggressive',
      notes: 'no banks',
    })
  })

  it('adds tickers to the candidates, lists every one searchably, and says which are missing', async () => {
    window.localStorage.setItem(
      'pyqxel.picksProfile',
      JSON.stringify({ years: '1', added: ['ionq', 'QTUM', 'NOPE'] }),
    )
    const calls = serve({
      ...STATUS,
      'GET /api/v1/picks': () => json({ items: [] }),
      'POST /api/v1/picks/candidates': () =>
        json({
          candidates: [
            {
              symbol: 'NVDA',
              name: 'NVIDIA Corporation',
              asset_type: 'stock',
              sector: 'Technology',
              lenses: ['largest companies', '12-month momentum'],
              added: false,
            },
            { symbol: 'IONQ', name: 'IonQ, Inc.', asset_type: 'stock', lenses: [], added: true },
            { symbol: 'QTUM', name: 'Quantum ETF', asset_type: 'etf', lenses: [], added: true },
          ],
          missing: ['NOPE'],
          own: true,
        }),
      'POST /api/v1/picks/stream': () =>
        new Response(
          `event: result\ndata: ${JSON.stringify(picks('Quantum.', { cached: false }))}\n\n`,
        ),
    })
    renderPage('/picks/new')

    expect(await screen.findByText(/NOPE is not in your screener/)).toBeInTheDocument()
    await userEvent.click(screen.getByText(/See every ticker Claude would weigh \(3\)/))
    expect(screen.getByText('Leads on largest companies and 12-month momentum')).toBeInTheDocument()
    await userEvent.type(screen.getByRole('searchbox', { name: 'Search the list' }), 'quantum')
    expect(screen.getByRole('link', { name: 'QTUM' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'NVDA' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Remove NOPE' }))
    await userEvent.click(screen.getByRole('button', { name: 'Get Claude’s Picks' }))
    await screen.findByText('Quantum.')
    const asked = calls.filter((call) => call.key === 'POST /api/v1/picks/candidates')
    expect(asked[0]?.body).toMatchObject({ added_symbols: ['IONQ', 'QTUM', 'NOPE'] })
    expect(calls.find((call) => call.key === 'POST /api/v1/picks/stream')?.body).toMatchObject({
      added_symbols: ['IONQ', 'QTUM'],
    })
  })

  it('keeps the form on its own tab, and moves an old link to the form there', async () => {
    serve({ ...STATUS, 'GET /api/v1/picks': () => json({ items: [] }) })
    renderPage('/picks#picks-form')

    // An older link to the form opens the Make New Picks tab.
    expect(await screen.findByRole('spinbutton', { name: 'Hold for, years' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Make New Picks' })).toHaveClass('active')

    await userEvent.click(screen.getByRole('link', { name: 'Your Picks' }))
    expect(await screen.findByText(/No picks yet/)).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton', { name: 'Hold for, years' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Make your first picks' })).toHaveAttribute(
      'href',
      '/picks/new',
    )
  })

  it('will not ask without a holding period of at least a week', async () => {
    serve({ ...STATUS, 'GET /api/v1/picks': () => json({ items: [] }) })
    renderPage('/picks/new')

    await userEvent.clear(await screen.findByRole('spinbutton', { name: 'Hold for, years' }))

    expect(screen.getByRole('alert')).toHaveTextContent('Hold for at least one week.')
    expect(screen.getByRole('button', { name: 'Get Claude’s Picks' })).toBeDisabled()
  })

  it('keeps a tax-free tick and a pasted answer until the list is saved', async () => {
    localStorage.setItem('pyqxel.saved.owner', 'ann')
    localStorage.setItem('pyqxel.picksProfile', JSON.stringify({ years: '1', holdings: [1] }))
    const calls = serve({
      ...STATUS,
      'GET /api/v1/portfolio/portfolios': () =>
        json({ portfolios: [{ portfolio: 1, name: 'Weekly', holdings: 2, account_type: null }] }),
      'POST /api/v1/picks/wait-plans': () => json({ per_minute: 5, choices: [], full: null }),
      'POST /api/v1/picks/prompt': () =>
        json({ prompt: '# Picks', filename: 'p.md', prompt_tokens: 10, context: {} }),
      'POST /api/v1/picks/import': () => json(picks('From outside.')),
    })
    const first = renderPage('/picks/new')
    await userEvent.click(await screen.findByRole('checkbox', { name: /^Weekly/ }))
    await userEvent.click(screen.getByText('Use Claude outside the app, without API costs'))
    await userEvent.click(await screen.findByRole('button', { name: 'Get the prompt' }))
    await screen.findByRole('button', { name: 'Copy prompt' })
    await userEvent.type(screen.getByLabelText('Claude’s answer'), 'an answer')
    first.unmount()

    renderPage('/picks/new')
    expect(await screen.findByRole('checkbox', { name: /^Weekly/ })).toBeChecked()
    expect(screen.getByLabelText('Claude’s answer')).toHaveValue('an answer')
    await userEvent.click(screen.getByRole('button', { name: 'Save picks' }))
    expect(await screen.findByText('From outside.')).toBeInTheDocument()

    const saved = calls.find((call) => call.key === 'POST /api/v1/picks/import')?.body
    expect(saved).toMatchObject({
      response: 'an answer',
      request: { untaxed_portfolios: [1] },
    })
    const kept = JSON.parse(localStorage.getItem('pyqxel.picksProfile') ?? '{}')
    expect(kept).toMatchObject({ untaxedNow: [], holdings: [1] })
    expect(localStorage.getItem('pyqxel.exportedPrompt.@ann.picks.answer')).toBeNull()
  })

  it('says no articles are left to write up once a background prompt is completed', async () => {
    const plan = {
      pending: true,
      asked: 1,
      jobs: [],
      batches: [
        {
          number: 1,
          of: 1,
          asked: 1,
          prompt: '# Articles',
          filename: 'a.md',
          groups: [{ name: 'NVDA', count: 1, links: ['https://example.com/a'] }],
        },
      ],
    }
    const exported = { prompt: '# Picks', filename: 'p.md', prompt_tokens: 10, context: {} }
    serve({
      ...STATUS,
      'POST /api/v1/picks/wait-plans': () => json({ per_minute: 5, choices: [], full: null }),
      'GET /api/v1/picks/background': () =>
        json({
          available: true,
          state: 'done',
          kind: 'prompt',
          created_at: '2026-12-27T01:00:00Z',
          finished_at: '2026-12-27T03:00:00Z',
          prompt_ready: true,
          outside_articles: true,
          articles_pending: true,
        }),
      'GET /api/v1/picks/background/prompt': () => json({ ...exported, outside_articles: plan }),
      'POST /api/v1/picks/articles/check': () => json({ asked: 1, found: 1 }),
      'POST /api/v1/picks/articles/import': () =>
        json({ ...exported, outside_articles: { ...plan, pending: false, found: 1 } }),
    })
    renderPage('/picks/new')
    await userEvent.click(screen.getByText('Use Claude outside the app, without API costs'))
    const note = /Its news articles are still to be written up/
    expect(await screen.findByText(note)).toBeInTheDocument()
    await userEvent.click(
      await screen.findByRole('button', { name: 'Get the prompt built in the background' }),
    )
    await userEvent.type(await screen.findByLabelText('Claude’s answer to batch 1'), 'write-ups')
    await userEvent.click(screen.getByRole('button', { name: 'Build the main prompt' }))

    expect(await screen.findByRole('button', { name: 'Copy prompt' })).toBeInTheDocument()
    expect(screen.queryByText(note)).toBeNull()
  })

  it('says where to turn on the screener when there is nothing to pick from', async () => {
    serve({
      'GET /api/v1/screener/status': () => json({ stocks: 0 }),
      'GET /api/v1/picks': () => json({ items: [] }),
    })
    renderPage('/picks/new')

    expect(await screen.findByText(/has no securities for your account yet/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'nightly screener refresh' })).toHaveAttribute(
      'href',
      '/screener/refresh',
    )
    expect(screen.getByRole('button', { name: 'Get Claude’s Picks' })).toBeDisabled()
  })

  it('lists saved picks with how they did, opens one with its performance, and deletes it', async () => {
    const older = '11111111-1111-1111-1111-111111111111'
    const saved = (id: string, made: string, horizon: string, gain: number) => ({
      id,
      generated_at: made,
      horizon,
      model: 'claude-opus-5-5',
      headline: 'x',
      symbols: ['NVDA', 'TSLA'],
      ends_on: '2027-11-13',
      ended: horizon === '2 weeks',
      total_return: gain,
      benchmark_return: 0.02,
      excess_return: gain - 0.02,
    })
    const calls = serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () => json(picks('The latest.', { id: 'latest' })),
      'GET /api/v1/picks/performance': (_init, url) =>
        json({
          benchmark: url.searchParams.get('benchmark'),
          benchmark_name:
            url.searchParams.get('benchmark') === 'QQQ' ? 'Nasdaq-100 (QQQ)' : 'S&P 500 (SPY)',
          items: [
            saved('latest', '2026-11-13T12:00:00Z', '1 year', 0.05),
            saved(older, '2026-10-01T12:00:00Z', '2 weeks', -0.04),
          ],
        }),
      [`GET /api/v1/picks/${older}`]: () => json(picks('An earlier idea.', { id: older })),
      [`GET /api/v1/picks/${older}/performance`]: (_init, url) =>
        json({
          id: older,
          benchmark: url.searchParams.get('benchmark'),
          benchmark_name: 'Nasdaq-100 (QQQ)',
          start: '2026-09-30',
          as_of: '2026-10-15',
          ends_on: '2026-10-15',
          ended: true,
          total_return: -0.04,
          benchmark_return: 0.02,
          excess_return: -0.06,
          picks: [
            {
              symbol: 'NVDA',
              weight: 0.6,
              start_price: 100,
              latest_price: 95,
              gain: -0.05,
              contribution: -0.03,
            },
          ],
          series: [],
        }),
      'GET /api/v1/picks/latest/performance': () =>
        json({
          id: 'latest',
          benchmark: 'SPY',
          benchmark_name: 'S&P 500 (SPY)',
          ends_on: '2027-11-13',
          ended: false,
          picks: [],
          series: [],
        }),
      [`DELETE /api/v1/picks/${older}`]: () => new Response(null, { status: 204 }),
    })
    renderPage()

    await screen.findByText('The latest.')
    const savedCard = () => document.getElementById('saved-picks')!
    await screen.findByRole('heading', { name: 'Saved Claude’s Picks' })
    // Under the Picks tab the saved lists show no returns; the Performance tab has them.
    await within(savedCard()).findByRole('table')
    expect(within(savedCard()).queryByText('+5.0%')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: 'Performance' }))
    const table = within(savedCard()).getByRole('table')
    expect(await within(table).findByText('+5.0%')).toBeInTheDocument()
    expect(within(table).getByText(/\(ended\)/)).toBeInTheDocument()

    const compare = screen.getByRole('group', { name: 'Compare saved picks with' })
    await userEvent.click(within(compare).getByRole('button', { name: 'Nasdaq-100' }))
    // The list is fetched again against the Nasdaq-100.
    await screen.findByRole('columnheader', { name: /Nasdaq-100/ })
    const compared = within(savedCard()).getByRole('table')
    await userEvent.click(within(compared).getByRole('button', { name: /Oct/ }))

    expect(await screen.findByText('An earlier idea.')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Earlier Picks' })).toBeInTheDocument()
    expect(await screen.findByText(/tracking stopped then/)).toBeInTheDocument()
    expect(screen.queryByText(/updates after 6 p\.m\. ET/)).not.toBeInTheDocument()
    const shown = document.getElementById('picks-performance')!
    expect(within(shown).getAllByText('-6.0%').length).toBeGreaterThan(0)
    expect(calls.some((call) => call.key === `GET /api/v1/picks/${older}/performance`)).toBe(true)
    expect(screen.getByRole('link', { name: 'Show in the screener' })).toHaveAttribute(
      'href',
      `/screener?picks=${older}`,
    )
    await userEvent.click(screen.getByRole('tab', { name: 'Picks' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete these picks' }))

    expect(await screen.findByText('The latest.')).toBeInTheDocument()
    expect(calls.some((call) => call.key === `DELETE /api/v1/picks/${older}`)).toBe(true)
  })

  it('says which close a running list is measured through, and when it updates', async () => {
    const id = '33333333-3333-3333-3333-333333333333'
    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () =>
        json(picks('A running list.', { id, generated_at: '2026-12-01T15:00:00Z' })),
      [`GET /api/v1/picks/${id}/performance`]: () =>
        json({
          id,
          benchmark: 'SPY',
          benchmark_name: 'S&P 500 (SPY)',
          start: '2026-11-30',
          as_of: '2026-12-08',
          ends_on: '2027-03-01',
          ended: false,
          picks: [],
          series: [],
        }),
    })
    renderPage()

    expect(
      await screen.findByText(
        /Through the close of Dec 8, 2026; updates after 6 p\.m\. ET each trading day · Tracked until Mar 1, 2027/,
      ),
    ).toBeInTheDocument()
  })

  it('says a list measured to the next open is measured there, and labels that point', async () => {
    // A one-week list made Nov 30, 2026: its period ended Dec 4, measured to the Dec 7 open.
    const id = '22222222-2222-2222-2222-222222222222'
    localStorage.setItem('pyqxel.picksNextOpen', JSON.stringify([id]))
    serve({
      ...STATUS,
      'GET /api/v1/picks/latest': () =>
        json(picks('A week of picks.', { id, generated_at: '2026-11-30T15:00:00Z' })),
      [`GET /api/v1/picks/${id}/performance`]: (_init, url) =>
        json({
          id,
          benchmark: 'SPY',
          benchmark_name: 'S&P 500 (SPY)',
          start: '2026-11-27',
          as_of: '2026-12-07',
          ends_on: '2026-12-04',
          ended: true,
          through_next_open: url.searchParams.get('through_next_open') === 'true',
          next_open: '2026-12-07',
          total_return: 0.012,
          benchmark_return: 0.008,
          excess_return: 0.004,
          picks: [
            {
              symbol: 'NVDA',
              weight: 0.6,
              start_price: 140,
              latest_price: 142,
              gain: 0.02,
              contribution: 0.012,
            },
            {
              symbol: 'BND',
              weight: 0.4,
              start_price: 74,
              latest_price: 74,
              gain: -0.00001,
              contribution: -0.000004,
            },
          ],
          series: [
            { date: '2026-11-27', picks: 0, benchmark: 0 },
            { date: '2026-12-04', picks: 0.01, benchmark: 0.006 },
            { date: '2026-12-07', picks: 0.012, benchmark: 0.008 },
          ],
        }),
    })
    renderPage()

    expect(
      await screen.findByText(/Period ended Dec 4, 2026; measured to the Dec 7 open/),
    ).toBeInTheDocument()
    expect(screen.queryByText(/tracking stopped then/)).not.toBeInTheDocument()
    // Its record is fixed, so nothing says when it updates.
    expect(screen.queryByText(/updates after 6 p\.m\. ET/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: 'Performance' }))
    const card = document.getElementById('picks-performance')!
    const bnd = within(card).getByRole('cell', { name: 'BND' }).closest('tr')!
    expect(within(bnd).getAllByText('0.0%')).toHaveLength(2)
    expect(within(bnd).queryByText(/-0\.0%/)).not.toBeInTheDocument()
    for (const cell of within(bnd).getAllByText('0.0%')) expect(cell).not.toHaveClass('down')

    await userEvent.click(within(card).getByRole('button', { name: 'Table' }))
    expect(within(card).getByRole('cell', { name: 'Dec 7 open' })).toBeInTheDocument()
    expect(within(card).queryByRole('cell', { name: 'Dec 7, 2026' })).not.toBeInTheDocument()
    localStorage.removeItem('pyqxel.picksNextOpen')
  })
})
