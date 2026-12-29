// Small parts of the interface that are easy to break unnoticed: the wheel over a share
// count, the holdings table keeping its height on the first edit, how a chosen option
// stands out in the dark theme, and the "i" beside the Stock page's volatility model.
import { apiKey, expect, overflow, signIn, test, type Page } from './fixtures'

test.beforeEach(async ({ page }) => {
  await signIn(page)
})

/** Opens the seeded portfolio, saying yes when the page asks before pricing it. */
async function openSeededPortfolio(page: Page): Promise<void> {
  await page.goto('/portfolio')
  await page.getByRole('button', { name: 'Portfolio 1', exact: true }).click()
  const load = page.getByRole('button', { name: 'Load', exact: true })
  const alfa = page.getByLabel('Shares of ALFA')
  await expect(load.or(alfa)).toBeVisible({ timeout: 15_000 })
  if (await load.isVisible()) await load.click()
  await expect(alfa).toHaveValue('3.5')
}

async function addHolding(page: Page, symbol: string): Promise<void> {
  await page.getByRole('combobox', { name: 'Add a holding' }).fill(symbol)
  await page
    .getByRole('option', { name: new RegExp(symbol) })
    .first()
    .click()
}

const height = (page: Page, selector: string) =>
  page
    .locator(selector)
    .first()
    .evaluate((element) => element.getBoundingClientRect().height)

test('the wheel over a share count scrolls the page and leaves the count alone', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'A phone has no mouse wheel.')
  await openSeededPortfolio(page)
  const shares = page.getByLabel('Shares of ALFA')
  await shares.click()
  await shares.hover()
  await page.mouse.wheel(0, -120)
  await page.mouse.wheel(0, 120)
  await expect(shares).toHaveValue('3.5')
  await expect(shares).not.toBeFocused()

  // The arrows and typing still set it, once the wheel has stopped over the field.
  await page.mouse.move(0, 0)
  await expect(shares).not.toBeFocused()
  await shares.focus()
  await page.keyboard.press('ArrowUp')
  await expect(shares).toHaveValue('4.5')
  await shares.fill('3.5')
})

test('adding a holding grows the table by one row, the first time as later', async ({ page }) => {
  await openSeededPortfolio(page)
  const box = page.getByRole('combobox', { name: 'Add a holding' })
  // Where the box sits within the holdings card, whatever the page's scroll.
  const boxTop = () =>
    box.evaluate(
      (element) =>
        element.getBoundingClientRect().top -
        document.querySelector('#holdings')!.getBoundingClientRect().top,
    )
  const rowHeight = await height(page, '.holdings-table tbody tr')

  for (const symbol of ['CHARL', 'DELTA']) {
    const before = await height(page, '#holdings')
    const top = await boxTop()
    await addHolding(page, symbol)
    await expect(page.getByLabel(`Shares of ${symbol}`)).toBeVisible()
    // Only the new row is added; nothing above the search box disappears or shrinks, so
    // the box moves down by exactly that row.
    expect(Math.round((await boxTop()) - top)).toBe(Math.round(rowHeight))
    // On a phone the hint beside the box wraps below it once there are unsaved edits.
    const grew = (await height(page, '#holdings')) - before
    expect(grew).toBeGreaterThanOrEqual(rowHeight - 1)
  }
  await page.getByRole('button', { name: 'Discard' }).click()
})

test('adding a ticker already held shows its row instead of adding it again', async ({ page }) => {
  await openSeededPortfolio(page)
  const rows = page.locator('.holdings-table tbody tr')
  const count = await rows.count()
  await addHolding(page, 'BRAVO')
  await expect(rows).toHaveCount(count)
  await expect(page.locator('tr.holding-highlight')).toHaveAttribute('data-symbol', 'BRAVO')
  await expect(page.getByLabel('Shares of BRAVO')).toBeFocused()
  await expect(page.locator('tr.holding-highlight')).toBeInViewport()
  // Nothing was edited, so there is nothing to save.
  await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible()
})

test.describe('in the dark theme', () => {
  test.use({ colorScheme: 'dark' })

  test('a chosen option stands out with AA contrast', async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem('pyqxel.theme', 'dark'))
    await openSeededPortfolio(page)
    const strip = page.getByRole('group', { name: 'Portfolio' })
    const chosen = strip.locator('button[aria-pressed="true"]')
    const other = strip.locator('button[aria-pressed="false"]').first()
    const look = await chosen.evaluate(colors)
    const plain = await other.evaluate(colors)
    // Text on the chosen fill, and the fill against the strip it sits in.
    expect(contrast(look.color, look.background)).toBeGreaterThanOrEqual(4.5)
    expect(look.background).not.toBe(plain.background)
    expect(contrast(look.ring, look.strip)).toBeGreaterThanOrEqual(3)
  })
})

test('the Stock page explains EWMA when it stands in for GARCH, and GARCH when used', async ({
  page,
}) => {
  // The test server has no market data, so the volatility answers are made up here: GARCH
  // refused for too short a history, and EWMA's estimate.
  let garch = false
  await page.route('**/api/v1/stocks/ALFA/volatility?*', (route) => {
    const model = new URL(route.request().url()).searchParams.get('model')
    if (model === 'garch' && !garch) {
      return route.fulfill({ status: 422, json: { detail: 'Too short a history for GARCH.' } })
    }
    return route.fulfill({ json: estimate(model === 'garch' ? 'garch' : 'ewma') })
  })
  await page.goto('/stocks/ALFA/risk')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  const card = page.locator('#volatility')
  await expect(load.or(card)).toBeVisible({ timeout: 15_000 })
  if (await load.isVisible()) await load.click()

  const ewma = card.getByRole('button', { name: 'About EWMA volatility model' })
  await expect(ewma).toBeVisible()
  await ewma.hover()
  await expect(page.getByRole('tooltip')).toContainText('too little history for GARCH')

  garch = true
  await page.reload()
  if (await load.isVisible().catch(() => false)) await load.click()
  const garchTip = card.getByRole('button', { name: 'About GARCH volatility model' })
  await expect(garchTip).toBeVisible()
  await garchTip.hover()
  await expect(page.getByRole('tooltip')).toContainText('big moves tend to follow big moves')
})

test('a tab shows its page’s heading at once, while its code and the account load', async ({
  page,
}, info) => {
  await signIn(page)
  // The saved settings and the pages' code are held back, as on a slow connection.
  let release = () => {}
  const held = new Promise<void>((go) => (release = go))
  await page.route('**/api/v1/me/saved', async (route) => {
    await held
    await route.continue()
  })
  await page.route('**/assets/PortfolioPage-*.js', async (route) => {
    await held
    await route.continue()
  })
  await page.goto('/')
  const tabs = page.getByRole('navigation', { name: 'Main' })
  await tabs.getByRole('link', { name: 'Portfolio' }).click()
  await expect(page.getByRole('heading', { name: 'Portfolio', level: 1 })).toBeVisible()
  await expect(page.locator('main').getByRole('status')).toHaveText('Loading…')
  await expect(tabs.getByRole('link', { name: 'Portfolio' })).toHaveClass(/active/)
  await page.screenshot({ path: info.outputPath('skeleton.png') })
  release()
  await expect(page.getByText(/Your holdings, how they could fare/)).toBeVisible()
  await expect(page.locator('[data-skeleton]')).toHaveCount(0)

  // One page's place is never left holding another's.
  await tabs.getByRole('link', { name: 'Markets' }).click()
  await expect(page.getByRole('heading', { name: 'Markets', level: 1 })).toBeVisible()
  await expect(page.getByText(/Your holdings, how they could fare/)).toHaveCount(0)
})

test('a page whose code cannot load says so, and offers a reload', async ({ page }) => {
  await signIn(page)
  await page.route('**/assets/BacktestPage-*.js', (route) => route.abort())
  await page.goto('/')
  await page
    .getByRole('navigation', { name: 'Main' })
    .getByRole('link', { name: 'Backtest' })
    .click()
  await expect(page.getByRole('heading', { name: 'This page needs a reload' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Reload' })).toBeVisible()
})

test('outside Claude is easy to find, and says why to use it', async ({ page }) => {
  await openSeededPortfolio(page)
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const way = page.locator('#ai-review .external-claude summary')
  await expect(way).toContainText('Use Claude outside the app, without API costs')
  await expect(way).toContainText('no API cost')
  await expect(way).toContainText('Recommended')
  await expect(way).toContainText('Best for long waits')
})

test('Settings says an Anthropic key is optional, since Claude works outside the app', async ({
  page,
}) => {
  await signIn(page)
  await page.goto('/settings')
  const coverage = page.locator('#key-coverage')
  await expect(coverage).toContainText('“Use Claude outside the app” gives the same prompt')
  await expect(page.locator('#provider-keys')).toContainText('this key is not required')
})

test('a key goes only in the field chosen, hidden, and no field looks like a password', async ({
  page,
  context,
}, info) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await signIn(page)
  await page.goto('/settings')
  const card = page.locator('#provider-keys')
  const anthropic = card.getByLabel('Anthropic API key')
  await expect(anthropic).toBeVisible()
  // Phones take password fields side by side for a new password and its confirmation.
  await expect(page.locator('input[type=password]')).toHaveCount(0)
  const fields = card.locator('input[name$=-key]')
  const names = await fields.evaluateAll((all) =>
    all.map((field) => [
      (field as HTMLInputElement).name,
      field.id,
      field.getAttribute('autocomplete'),
    ]),
  )
  expect(names.length).toBeGreaterThan(4)
  expect(new Set(names.map(([name]) => name)).size).toBe(names.length)
  expect(names.every(([name, id, fill]) => name === id && fill === 'off')).toBe(true)

  await page.evaluate(() => navigator.clipboard.writeText('sk-ant-pasted'))
  await anthropic.focus()
  await page.keyboard.press('ControlOrMeta+V')
  await expect(anthropic).toHaveValue('sk-ant-pasted')
  expect(
    await fields.evaluateAll((all) => all.filter((f) => (f as HTMLInputElement).value)),
  ).toHaveLength(1)
  await expect(anthropic).toHaveCSS('-webkit-text-security', 'disc')
  // Hidden as a password is, so it cannot be copied back out.
  await page.evaluate(() => navigator.clipboard.writeText('before'))
  await page.keyboard.press('ControlOrMeta+A')
  await page.keyboard.press('ControlOrMeta+C')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('before')
  await anthropic.scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('key-field.png') })
})

test('a browser that cannot hide a text field gets a password field for a key', async ({
  page,
}) => {
  await page.addInitScript(() => {
    CSS.supports = () => false
  })
  await signIn(page)
  await page.goto('/settings')
  await expect(page.getByLabel('Anthropic API key')).toHaveAttribute('type', 'password')
})

test('Settings lists the signed-in devices, and revokes one', async ({ page, request }, info) => {
  // A key for a script, named for this run, to revoke from the page.
  const name = `Lost laptop ${info.project.name}`
  const made = await request.post('/api/v1/me/api-keys', {
    headers: { Authorization: `Bearer ${apiKey()}` },
    data: { name },
  })
  expect(made.ok()).toBe(true)
  const { key } = (await made.json()) as { key: string }

  // Google's front end labels an empty answer text/html, as it did an older server's.
  await page.route('**/api/v1/me/api-keys/*', async (route) => {
    const response = await route.fetch()
    await route.fulfill({
      response,
      headers: { ...response.headers(), 'content-type': 'text/html' },
    })
  })
  await page.goto('/settings#sign-ins')
  const card = page.locator('#sign-ins')
  await expect(card.getByText('This device')).toBeVisible()
  await expect(card.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await card.getByRole('button', { name: new RegExp(`Revoke ${name}`) }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: 'Revoke' }).click()
  // Gone at once, with no error, and so not revocable again.
  await expect(card.getByText(name)).toHaveCount(0)
  await expect(card).not.toContainText('Something other than PyQxel')

  // The revoked key is refused from now on.
  const refused = await request.get('/api/v1/me', { headers: { Authorization: `Bearer ${key}` } })
  expect(refused.status()).toBe(401)
})

test('each signed-in device is named by the kind of device it came from', async ({
  page,
}, info) => {
  const key = (id: string, fields: Record<string, unknown>) => ({
    id,
    name: 'Google sign-in',
    prefix: `pq_${id.slice(-4)}`,
    created_at: '2026-11-20T15:00:00Z',
    last_used_at: null,
    revoked_at: null,
    expires_at: '2099-12-20T15:00:00Z',
    device: null,
    ...fields,
  })
  await page.route('**/api/v1/me/api-keys', (route) =>
    route.fulfill({
      json: [
        key('00000000-0000-4000-8000-00000000aa01', {
          device: 'Safari on iPhone',
          last_used_at: '2026-12-02T15:00:00Z',
        }),
        key('00000000-0000-4000-8000-00000000aa02', {
          name: 'Google sign-in (app)',
          device: 'PyQxel app on Mac',
          app_version: '0.3.0',
        }),
        key('00000000-0000-4000-8000-00000000aa03', {}),
      ],
    }),
  )
  await page.goto('/settings#sign-ins')
  const card = page.locator('#sign-ins')
  await expect(card.getByText('Safari on iPhone')).toBeVisible()
  await expect(card.getByText('PyQxel app on Mac')).toBeVisible()
  // The version the app last used, so an app that needs updating stands out.
  await expect(card.getByText(/version 0\.3\.0/)).toBeVisible()
  await expect(card.getByText('Device not recorded')).toBeVisible()
  await expect(card.getByText('Not yet').first()).toBeVisible()
  await card.screenshot({ path: info.outputPath('sign-ins.png') })
  expect(await overflow(page)).toBeLessThanOrEqual(0)
})

/** A volatility estimate for ALFA from `model`, with a short made-up history. */
function estimate(model: 'garch' | 'ewma') {
  const start = Date.UTC(2026, 0, 2)
  const points = Array.from({ length: 60 }, (_, day) => ({
    timestamp: new Date(start + day * 86_400_000).toISOString(),
    volatility: 0.25 + 0.05 * Math.sin(day / 6),
  }))
  const forecast = Array.from({ length: 21 }, (_, step) => ({
    step: step + 1,
    volatility: model === 'garch' ? 0.27 - step * 0.001 : 0.27,
  }))
  const common = {
    observations: 60,
    current_volatility: 0.27,
    realized_volatility: 0.25,
    conditional_volatility: points,
    forecast,
    warnings: [],
  }
  const fit =
    model === 'garch'
      ? {
          ...common,
          model,
          distribution: 'std',
          parameters: [],
          persistence: 0.95,
          half_life: 13.5,
          long_run_volatility: 0.24,
          log_likelihood: 150,
          aic: -4.9,
          bic: -4.8,
        }
      : { ...common, model, decay: 0.94, half_life: 11.2 }
  return {
    symbol: 'ALFA',
    period: '5y',
    interval: '1d',
    periods_per_year: 252,
    fit,
    coverage: 'full',
    notice: null,
  }
}

/** A chosen option's text, fill, and ring colors, and the strip's fill behind it. */
function colors(element: Element) {
  const style = getComputedStyle(element)
  const ring = /rgba?\([^)]*\)/.exec(style.boxShadow)?.[0] ?? style.color
  return {
    color: style.color,
    background: style.backgroundColor,
    ring,
    strip: getComputedStyle(element.parentElement!).backgroundColor,
  }
}

/** WCAG's contrast ratio between two `rgb(…)` colors. */
function contrast(first: string, second: string): number {
  const luminance = (color: string) => {
    const [r, g, b] = (color.match(/[\d.]+/g) ?? []).slice(0, 3).map((part) => {
      const channel = Number(part) / 255
      return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!
  }
  const [light, dark] = [luminance(first), luminance(second)].sort((a, b) => b - a)
  return (light! + 0.05) / (dark! + 0.05)
}

test('the Stock page compares the stock with its peers, and fits a phone', async ({
  page,
}, info) => {
  // The test server has no Finnhub or FMP key, so the peers are made up here.
  const row = (symbol: string, extra: Record<string, unknown>) => ({
    symbol,
    name: `${symbol.toLowerCase()} Example Inc.`,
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
  })
  await page.route('**/api/v1/stocks/ALFA/peers', (route) =>
    route.fulfill({
      json: {
        symbol: 'ALFA',
        industry: 'Semiconductors',
        screener_as_of: '2026-11-10',
        notice: null,
        rows: [
          row('ALFA', {
            subject: true,
            reasons: [],
            source: 'screener',
            market_cap: 1e12,
            pe_ratio: 11,
            operating_margin: 0.3,
            volatility: 0.28,
          }),
          row('BRAVO', {
            reasons: ['finnhub', 'fmp'],
            market_cap: 5e11,
            pe_ratio: 8,
            operating_margin: 0.2,
            return_1y: 0.12,
            beta: 1.1,
          }),
          row('CHARL', {
            reasons: ['industry'],
            source: 'screener',
            market_cap: 3e11,
            pe_ratio: 40,
            revenue_growth: 0.25,
            volatility: 0.45,
          }),
        ],
      },
    }),
  )
  await page.goto('/stocks/ALFA')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  const card = page.locator('#peers')
  await expect(load.or(card)).toBeVisible({ timeout: 15_000 })
  if (await load.isVisible()) await load.click()

  await expect(card.getByRole('link', { name: 'BRAVO' })).toBeVisible()
  await expect(card.getByText('Named as a competitor').first()).toBeVisible()
  await expect(card.getByText('Same industry', { exact: true })).toBeVisible()
  await expect(card.getByRole('button', { name: 'About Peers' })).toBeVisible()
  await card.scrollIntoViewIfNeeded()
  await card.screenshot({ path: info.outputPath('peers.png') })
  expect(await overflow(page)).toBeLessThanOrEqual(0)
})

test('Settings says which version of PyQxel this is', async ({ page }, info) => {
  await page.goto('/settings/account')
  const version = page.locator('#app-version')
  await expect(version).toHaveText(/^PyQxel \d+\.\d+\.\d+/)
  // The server here is this build, so no separate server version is shown.
  await expect(version).not.toContainText('server')
  await version.scrollIntoViewIfNeeded()
  await version.screenshot({ path: info.outputPath('version.png') })
})

test('billing offers automatic top-ups on a saved card, not a subscription', async ({
  page,
}, info) => {
  // The test server does not bill, so its answer is given here.
  await page.route('**/api/v1/me/billing', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        exempt: false,
        credit_usd: 1.5,
        subscription: null,
        can_refresh: true,
        next_refresh_usd: 0.04,
        can_make_scheduled_picks: true,
        scheduled_picks_usd: 0.02,
        last_30_days_usd: 0.9,
        last_30_days_runs: 30,
        entries: [
          {
            kind: 'top_up',
            credit_usd: 10,
            subscription_usd: 0,
            created_at: '2026-11-30T12:00:00Z',
          },
        ],
        min_top_up_cents: 500,
        max_top_up_cents: 50000,
        card_fee_cents: 30,
        card_fee_rate: 0.029,
        billing_fee_rate: 0.007,
        international_fee_rate: 0.015,
        dispute_fee_cents: 1500,
        min_charge_cents: 50,
        closed_country: null,
        auto_top_up: {
          enabled: true,
          card: 'Visa ending in 4242',
          below_usd: 2,
          amount_usd: 10,
          last_at: '2026-11-30T12:00:00Z',
          error: null,
        },
        subscriptions_offered: false,
        refund_requests: true,
      },
    }),
  )
  await page.route('**/api/v1/me/billing/refund-request', (route) =>
    route.fulfill({ json: { credit_usd: 1.5 } }),
  )
  await signIn(page)
  await page.goto('/settings#billing')

  const billing = page.locator('#billing')
  await expect(billing.getByText(/On, with your Visa ending in 4242/)).toBeVisible()
  await expect(billing.getByRole('button', { name: 'Turn off' })).toBeVisible()
  await expect(billing.getByRole('button', { name: /subscribe/i })).toHaveCount(0)
  // A saved card needs no second checkbox to save it.
  await expect(billing.getByRole('checkbox', { name: /top up automatically/i })).toHaveCount(0)

  // A refund is asked for with two clicks and nothing typed; no address is shown.
  await billing.getByRole('button', { name: 'Request a refund of my unused credit' }).click()
  await billing.getByRole('button', { name: 'Send the request' }).click()
  await expect(billing.getByText(/Your request to refund \$1\.50 was sent/)).toBeVisible()
  await expect(billing.getByText(/@/)).toHaveCount(0)
  await billing.screenshot({ path: info.outputPath('billing.png') })
})

test('saved stock reports and simulations are listed and can be deleted', async ({
  page,
}, info) => {
  const reports = [
    {
      app_version: '0.1.0',
      id: '00000000-0000-4000-8000-000000000001',
      generated_at: '2026-11-30T15:00:00Z',
      symbol: 'ALFA',
      kind: 'thesis',
      period: '1y',
      include_filings: true,
      model: 'claude-opus-5-5',
      effort: 'medium',
      headline: 'An old thesis to delete.',
    },
    {
      app_version: '0.1.0',
      id: '00000000-0000-4000-8000-000000000002',
      generated_at: '2026-11-29T15:00:00Z',
      symbol: 'BRAVO',
      kind: 'risk',
      period: '1y',
      include_filings: true,
      model: 'claude-opus-5-5',
      effort: 'medium',
      headline: 'Another stock’s risks.',
    },
  ]
  const deleted: string[] = []
  await page.route('**/api/v1/analyses?**', (route) => {
    const symbol = new URL(route.request().url()).searchParams.get('symbol')
    const items = reports.filter(
      (r) => !deleted.includes(r.id) && (symbol === null || r.symbol === symbol),
    )
    return route.fulfill({ json: { items, total: items.length, limit: 200, offset: 0 } })
  })
  await page.route('**/api/v1/analyses/*', (route) => {
    if (route.request().method() !== 'DELETE') return route.fulfill({ status: 404, json: {} })
    deleted.push(route.request().url().split('/').pop()!)
    return route.fulfill({ status: 204 })
  })
  await page.goto('/stocks/ALFA#ai-report')
  const panel = page.locator('#ai-report')
  await panel.getByText(/^Saved reports/).click()
  await expect(panel.getByText('An old thesis to delete.')).toBeVisible()
  await expect(panel.getByText('Another stock’s risks.')).toHaveCount(0)
  await panel.getByRole('button', { name: 'Every stock' }).click()
  await expect(panel.getByRole('link', { name: 'BRAVO' })).toBeVisible()
  await panel.getByRole('button', { name: /Delete the ALFA report/ }).click()
  await expect(panel.getByText('An old thesis to delete.')).toHaveCount(0)
  await panel.getByText(/^Saved reports/).scrollIntoViewIfNeeded()
  await panel.screenshot({ path: info.outputPath('saved-reports.png') })

  let simulations = [
    {
      app_version: '0.2.0',
      id: '00000000-0000-4000-8000-000000000003',
      saved_at: '2026-11-30T16:00:00Z',
      symbols: ['ALFA', 'BRAVO'],
      horizon: 63,
      paths: 5000,
      dependence: 'student_t',
      marginals: 'empirical',
      rebalancing: 'daily',
      expected_return: 0.021,
      probability_of_loss: 0.38,
      value_at_risk_95: 0.09,
      conditional_value_at_risk_95: 0.12,
    },
  ]
  await page.route('**/api/v1/portfolio/simulations?**', (route) =>
    route.fulfill({
      json: { items: simulations, total: simulations.length, limit: 200, offset: 0 },
    }),
  )
  await page.route('**/api/v1/portfolio/simulations/*', (route) => {
    simulations = []
    return route.fulfill({ status: 204 })
  })
  await page.goto('/portfolio/risk')
  const card = page.locator('#simulation')
  await card.getByText(/^Saved simulations/).click()
  // The seeded portfolio holds other tickers, so this run shows under All.
  await expect(card.getByText('No saved runs of these holdings.')).toBeVisible()
  await card.getByRole('button', { name: 'All', exact: true }).click()
  await expect(card.getByText('Student t copula')).toBeVisible()
  await expect(card.getByText('38%')).toBeVisible()
  await card.screenshot({ path: info.outputPath('saved-simulations.png') })
  await card.getByRole('button', { name: /Delete the simulation/ }).click()
  await expect(card.getByText('No saved simulations.')).toBeVisible()
})

test('a card can be minimized to its heading, stays so, and opens again', async ({
  page,
}, info) => {
  test.skip(
    info.project.name === 'phone',
    'The choice follows the account, which the phone shares.',
  )
  await page.goto('/settings')
  const card = page.locator('#data-coverage')
  await expect(card.locator('.coverage-list')).toBeVisible()
  await card.getByRole('button', { name: 'Minimize Market Data, by Kind' }).click()
  await expect(card.getByRole('heading', { name: 'Market Data, by Kind' })).toBeVisible()
  await expect(card.locator('.coverage-list')).toBeHidden()
  await card.screenshot({ path: info.outputPath('card-minimized.png') })

  // Remembered on the next visit; a click anywhere on the card opens it again.
  await page.reload()
  const show = card.getByRole('button', { name: 'Show Market Data, by Kind' })
  await expect(show).toHaveAttribute('aria-expanded', 'false')
  await card.getByRole('heading', { name: 'Market Data, by Kind' }).click()
  await expect(card.getByRole('button', { name: 'Minimize Market Data, by Kind' })).toBeVisible()
  await expect(card.locator('.coverage-list')).toBeVisible()
})

test('the Stock page is split into tabs, and a link to a card opens its tab', async ({ page }) => {
  await page.goto('/stocks/ALFA#volatility')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  const card = page.locator('#volatility')
  await expect(load.or(card)).toBeVisible({ timeout: 15_000 })
  if (await load.isVisible()) await load.click()
  await expect(page).toHaveURL(/\/stocks\/ALFA\/risk#volatility$/)
  await expect(page.locator('#price')).toBeHidden()

  const tabs = page.getByRole('navigation', { name: 'ALFA pages' })
  await tabs.getByRole('link', { name: 'Overview' }).click()
  await expect(page.locator('#price')).toBeVisible()
  await expect(page.locator('#volatility')).toBeHidden()
  await tabs.getByRole('link', { name: 'AI Report' }).click()
  await expect(page.locator('#ai-report')).toBeVisible()
  // The gate's answer holds for the whole stock, so no tab asks again.
  await expect(load).toHaveCount(0)
})

test('at 320 pixels the pages fit, checkbox labels keep apart, and the wait choice shows whole', async ({
  page,
}, info) => {
  test.skip(info.project.name !== 'phone', 'a phone-width check')
  await page.setViewportSize({ width: 320, height: 800 })
  // The Backtest page's tab strip and its "i" once pushed the page, and the tab bar, 4
  // pixels wide.
  for (const path of ['/backtest', '/backtest?mode=universe', '/picks/new']) {
    await page.goto(path)
    await expect(page.locator('main h1')).toBeVisible()
    expect(await overflow(page), path).toBeLessThanOrEqual(0)
    const bar = await page.locator('nav.nav').boundingBox()
    expect(bar?.width, `the tab bar on ${path}`).toBeLessThanOrEqual(320)
  }

  // Each checkbox label is as tall as its wrapped text, so the next one starts below it.
  const labels = page.locator('#picks-form label.checkbox')
  await expect(labels.first()).toBeVisible()
  const boxes = await labels.evaluateAll((all) =>
    all.map((label) => {
      const box = label.getBoundingClientRect()
      return { top: box.top, bottom: box.bottom, fits: label.scrollHeight <= label.clientHeight }
    }),
  )
  expect(boxes.length).toBeGreaterThan(1)
  boxes.forEach((box, i) => {
    expect(box.fits, `label ${i} holds its text`).toBe(true)
    if (i > 0) expect(box.top).toBeGreaterThanOrEqual(boxes[i - 1].bottom - 0.5)
  })

  // The wait choice is as wide as its chosen name, or, where a font draws that wider than
  // the card, as wide as the whole row under its label, and never past the card.
  const wait = page.getByRole('combobox', { name: 'Wait for more data' })
  await wait.scrollIntoViewIfNeeded()
  const fit = await wait.evaluate((select) => {
    const card = select.closest('.card')!.getBoundingClientRect()
    const row = select.parentElement!.getBoundingClientRect()
    const probe = select.cloneNode(true) as HTMLSelectElement
    probe.style.cssText = 'position:absolute;visibility:hidden;max-width:none;width:auto'
    document.body.append(probe)
    probe.value = (select as HTMLSelectElement).value
    const needed = probe.getBoundingClientRect().width
    probe.remove()
    const box = select.getBoundingClientRect()
    return { needed, row: row.width, width: box.width, right: box.right, cardRight: card.right }
  })
  expect(fit.width).toBeGreaterThanOrEqual(Math.min(fit.needed, fit.row) - 0.5)
  expect(fit.right).toBeLessThanOrEqual(fit.cardRight)
})
