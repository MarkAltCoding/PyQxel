// The screener and the portfolio, on the universe and holdings scripts/e2e_seed.py stored.
import { expect, signIn, test, type Page } from './fixtures'

/** Opens the Make New Picks tab of Claude's Picks from the tab strip. */
async function openMakePicks(page: Page) {
  await page.getByRole('link', { name: 'Make New Picks' }).click()
  await expect(page.locator('#picks-form')).toBeVisible()
}

/** Opens `portfolio`, saying yes when the page asks before pricing its holdings. */
async function openPortfolio(page: Page, portfolio: number): Promise<void> {
  await page.getByRole('button', { name: `Portfolio ${portfolio}`, exact: true }).click()
  const load = page.getByRole('button', { name: 'Load', exact: true })
  const holdings = page.locator('#holdings')
  await expect(load.or(holdings)).toBeVisible({ timeout: 15_000 })
  if (await load.isVisible()) await load.click()
  await expect(holdings).toBeVisible()
}

test.beforeEach(async ({ page }) => {
  await signIn(page)
})

test('the screener narrows to Nasdaq and sorts by a column', async ({ page }, info) => {
  test.skip(info.project.name === 'phone', 'The results table is checked at desktop width.')
  // The S&P 500, the default, needs the SEC's filings, which the tests do not reach, so
  // the screen starts from a saved one of everything.
  await page.addInitScript(() =>
    localStorage.setItem(
      'pyqxel.screen',
      JSON.stringify({ universe: 'all', sort: 'market_cap', descending: true }),
    ),
  )
  await page.goto('/screener')
  const universe = page.getByLabel('Universe', { exact: true })
  const symbols = page.locator('#matches table.data tbody tr td.symbol')
  const ranks = page.locator('#matches table.data tbody tr td:first-child.num')

  // ALFA and ALFB are share classes of one company: together, under one number and name.
  await expect(symbols).toHaveText(['ALFA', 'ALFB', 'BRAVO', 'CHARL', 'DELTA'])
  await expect(ranks).toHaveText(['1', '2', '3', '4'])
  await expect(page.getByRole('cell', { name: 'Alfa Example Inc.' })).toHaveCount(1)

  await universe.selectOption('nasdaq')
  await expect(symbols).toHaveText(['ALFA', 'ALFB', 'CHARL'])

  await universe.selectOption('all')
  await page.getByRole('button', { name: 'P/E', exact: true }).click()
  await expect(symbols.first()).toHaveText('BRAVO')

  // The quality filters are offered, each explained by its "i".
  const add = page.getByLabel('Add a filter')
  for (const name of [
    'EPS (5-year average)',
    'P/E (5-year average)',
    'Earnings swings',
    'ROIC',
    'Net debt / EBITDA',
    'F-score',
    'Forward P/E',
    'Forward EPS',
    'Estimate change, 1 month',
    'Estimate change, 3 months',
    '1-week return',
    'Share of 52-week high',
    'Best day this month',
  ])
    await expect(add.locator('option', { hasText: name })).toHaveCount(1)
  await add.selectOption({ label: 'F-score' })
  await expect(page.getByLabel('F-score min')).toBeVisible()
  // The filter adds a column too, explained by the same "i".
  await expect(page.getByRole('button', { name: 'About Piotroski F-score' })).toHaveCount(2)
  await page.getByRole('button', { name: 'About Piotroski F-score' }).first().click()
  await expect(page.getByRole('tooltip')).toContainText('7 to 9')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Remove the F-score filter' }).click()
})

test('the portfolio keeps fractional shares, and removing a holding waits for Save', async ({
  page,
}) => {
  await page.goto('/portfolio')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  if (await load.isVisible().catch(() => false)) await load.click()

  // The portfolio open last follows the account, so the seeded one is chosen first.
  await openPortfolio(page, 1)
  await expect(page.getByLabel('Shares of ALFA')).toHaveValue('3.5')
  await page.getByRole('button', { name: 'Remove BRAVO' }).click()
  await expect(page.getByLabel('Shares of BRAVO')).toHaveCount(0)

  // Unsaved, so the holding is back after a reload.
  await page.reload()
  if (await load.isVisible().catch(() => false)) await load.click()
  await expect(page.getByLabel('Shares of BRAVO')).toBeVisible()
})

test('a holding set to 0 shares is removed when the portfolio is saved', async ({ page }) => {
  await page.goto('/portfolio')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  if (await load.isVisible().catch(() => false)) await load.click()

  // A fifth portfolio, so the seeded one is left as the other tests expect it.
  await openPortfolio(page, 5)
  await page.getByRole('combobox', { name: 'Add a holding' }).fill('DELTA')
  await page.getByRole('option', { name: /DELTA/ }).first().click()
  await page.getByLabel('Shares of DELTA').fill('4')
  await page.getByRole('combobox', { name: 'Add a holding' }).fill('CHARL')
  await page.getByRole('option', { name: /CHARL/ }).first().click()
  await page.getByLabel('Shares of CHARL').fill('2')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible()

  await page.getByLabel('Shares of DELTA').fill('0')
  await expect(page.getByText('Saving removes DELTA, set to 0 shares.')).toBeVisible()
  const save = page.getByRole('button', { name: 'Save', exact: true })
  await expect(save).toBeEnabled()
  await save.click()

  await expect(page.getByLabel('Shares of DELTA')).toHaveCount(0)
  await page.reload()
  if (await load.isVisible().catch(() => false)) await load.click()
  await expect(page.getByLabel('Shares of CHARL')).toHaveValue('2')
  await expect(page.getByLabel('Shares of DELTA')).toHaveCount(0)
  await openPortfolio(page, 1)
})

test('a portfolio is set as a Roth IRA, and several are reviewed each with its own plan', async ({
  page,
}) => {
  await page.goto('/portfolio')
  const load = page.getByRole('button', { name: 'Load', exact: true })
  if (await load.isVisible().catch(() => false)) await load.click()

  // A second portfolio with a holding, so there are several to review together.
  await openPortfolio(page, 4)
  await page.getByRole('combobox', { name: 'Add a holding' }).fill('CHARL')
  await page.getByRole('option', { name: /CHARL/ }).first().click()
  await page.getByLabel('Shares of CHARL').fill('1')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible()

  const type = page.getByRole('combobox', { name: 'Account type' })
  await type.selectOption('roth_ira')
  const room = page.getByLabel('Room left to contribute this year, in dollars')
  await expect(room).toBeVisible()
  await room.fill('100')
  await room.blur()
  const holdings = page.locator('#holdings')
  await holdings.getByText(/Yearly contribution limits/).click()
  await expect(holdings.getByText(/These limits are for the 2026 and 2027 tax years/)).toBeVisible()
  await page.reload()
  if (await load.isVisible().catch(() => false)) await load.click()
  await expect(page.getByRole('combobox', { name: 'Account type' })).toHaveValue('roth_ira')
  await expect(page.getByLabel('Room left to contribute this year, in dollars')).toHaveValue('100')

  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const review = page.locator('#ai-review')
  await review.getByRole('button', { name: 'Several together', exact: true }).click()
  await expect(review.getByRole('checkbox', { name: /Portfolio 1/ })).toBeChecked()
  await expect(review.getByRole('checkbox', { name: /Portfolio 4 · Roth IRA/ })).toBeChecked()
  await review.getByRole('button', { name: 'Each with its own plan', exact: true }).click()
  await review.getByRole('button', { name: 'Goals for each account', exact: true }).click()
  await review.getByText('Tailor the plan to your goals (optional)').click()
  await expect(
    review.getByLabel('Cash in Portfolio 1 to invest, not in a holding or fund, in dollars'),
  ).toBeVisible()
  await expect(review.getByLabel('Horizon for Portfolio 4')).toBeVisible()
  await expect(review.getByText(/\$100 room left/)).toBeVisible()
  await expect(review.getByLabel('New cash to invest, in dollars')).toHaveCount(1)

  // Left as the other tests expect it.
  await review.getByRole('button', { name: 'This portfolio' }).click()
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'Holdings' })
    .click()
  await page.getByRole('combobox', { name: 'Account type' }).selectOption('')
  await page.getByRole('button', { name: 'Remove CHARL' }).click()
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible()
  await openPortfolio(page, 1)
})

test('Claude’s Picks are shown, and the screener can list them alone', async ({ page }, info) => {
  test.skip(info.project.name === 'phone', 'The results table is checked at desktop width.')
  await page.goto('/picks')

  await expect(page.getByText('Cheap growth, with a bond fund to steady it.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'BRAVO', exact: true })).toBeVisible()
  await expect(page.getByText(/Not in your screener/)).toBeVisible()
  // What the list was made for, and which model wrote it, here and among the saved ones.
  await expect(page.locator('#picks .asked-for')).toContainText('written by Claude Opus 5.5')
  await expect(page.locator('#saved-picks')).toContainText('Opus 5.5')
  await expect(page.locator('#picks .asked-for')).toContainText('at medium effort')
  // What it cost on the Anthropic key, explained.
  const byline = page.locator('#picks .disclaimer', { hasText: 'Written by' })
  await expect(byline).toContainText('cost about $2.20 when made')
  await expect(byline.getByRole('button', { name: /Cost on your Anthropic key/ })).toBeVisible()
  // The orders to place at a broker, with the contingency and the stop-loss.
  const steps = page.locator('.pick-order-steps').first()
  await expect(steps).toContainText('limit order at $48.25')
  await expect(steps).toContainText('keep the money in cash')
  await expect(steps).toContainText('stop-loss) at $42.00')
  // The plan's estimated swings beside its target, explained, and what to do above it.
  const swings = page.locator('#picks .plan-risk')
  await expect(swings).toContainText(
    'Estimated swings: 19% a year, against a 16% target for a moderate risk tolerance',
  )
  await expect(swings).toContainText('Beta 1.05')
  await expect(swings.getByRole('button', { name: 'About Estimated swings' })).toBeVisible()
  await expect(
    page.getByText(
      /swing 3\.0 percentage points more a year than your target\. BRAVO and CHARL add the most\./,
    ),
  ).toBeVisible()

  await page.getByRole('link', { name: 'Show in the screener' }).click()
  await expect(page).toHaveURL(/\/screener\?picks=latest/)
  await expect(page.getByLabel('Universe', { exact: true })).toHaveValue('picks')
  // BNDX is not in the screener, so only the two stocks are listed.
  await expect(page.locator('#matches table.data tbody tr td.symbol')).toHaveText([
    'BRAVO',
    'CHARL',
  ])
})

test('an automatic check’s flags are noticed on the list and kept under Saved Checks', async ({
  page,
}, info) => {
  await page.goto('/picks')

  // The seeded evening flagged an exit and an event; the notice never advises selling.
  const notice = page
    .locator('#picks')
    .getByText(/BRAVO reached its stop-loss/)
    .first()
  await expect(notice).toBeVisible()
  await expect(page.locator('#picks')).toContainText('not as a reason to sell')
  await expect(page.getByRole('checkbox', { name: /Automatic checks/ })).toBeChecked()
  await expect(page.getByText('Checked through Nov 12')).toBeVisible()

  await page.getByRole('button', { name: 'See the checks' }).click()
  const panel = page.getByRole('tabpanel', { name: /Saved Checks/ })
  await expect(panel.getByText('Stop-loss', { exact: true })).toBeVisible()
  await expect(panel.getByText('Charl wins a hospital contract')).toBeVisible()
  // A serious filing comes first and asks for a Claude check now.
  const serious = panel.locator('.check-flag').first()
  await expect(serious).toContainText('Filed an 8-K with the SEC on Thu, Nov 12')
  await expect(serious).toContainText('Ask Claude to check this holding now.')
  await expect(serious.getByRole('button', { name: /Serious filing/ })).toBeVisible()
  await expect(panel.getByText(/Automatic/).first()).toBeVisible()

  // The seeded Claude check: its model and effort, a line per holding, reasons on click.
  await expect(panel.getByText('Claude check', { exact: true })).toBeVisible()
  await expect(panel.getByText(/Opus 5\.5.*high/i)).toBeVisible()
  // Its overview, then its main developments and what to watch as lists.
  await expect(
    panel.getByText("Most of the list holds up; BRAVO's case has weakened."),
  ).toBeVisible()
  await expect(
    panel.getByRole('list', { name: 'Main developments' }).getByRole('listitem'),
  ).toHaveText(['BRAVO cut its guidance.', 'CHARL won a hospital contract.'])
  await expect(panel.getByRole('list', { name: 'What to watch' }).getByRole('listitem')).toHaveText(
    ["BRAVO's reset guidance", "what CHARL's 8-K says"],
  )
  await panel
    .locator('.check-card')
    .filter({ has: page.getByText('Claude check', { exact: true }) })
    .first()
    .screenshot({ path: info.outputPath('claude-check.png') })
  const advice = panel.getByRole('list', { name: /Advice of/ })
  await expect(advice.getByText('Trim', { exact: true })).toBeVisible()
  await expect(
    advice.getByText(/to 10% at the next open; the rest to the buys below/),
  ).toBeVisible()
  await expect(advice.getByText(/guidance was cut/)).toBeHidden()
  await advice.getByText('BRAVO').click()
  await expect(advice.getByText(/guidance was cut/)).toBeVisible()
  // Where the money goes: an add to a pick, with its order on click.
  const buys = panel.getByRole('list', { name: /Buys of/ })
  await expect(buys.getByText('Add', { exact: true })).toBeVisible()
  await buys.getByText('CHARL').click()
  await expect(
    buys.getByText(/Limit \$30\.00 through Nov 13, 2026 · else cash · stop \$27\.00/),
  ).toBeVisible()
  // The note the last check before the next picks wrote for them, its lines kept.
  await expect(panel.getByText('For your next picks', { exact: true })).toBeVisible()
  await expect(panel.getByText(/Keep ALFA past the period while it holds \$40\./)).toBeVisible()
})

test('a Claude check is offered beside the automatic checks, in the app or outside it', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 800 })
  await page.goto('/picks')

  // The automatic check's notice links to the button, whose options open on click.
  await page.getByRole('button', { name: 'Run a Claude check' }).click()
  await expect(page.getByRole('button', { name: 'Run a check' })).toHaveAttribute(
    'aria-expanded',
    'true',
  )
  await expect(page.getByRole('button', { name: 'Run it in the app' })).toBeVisible()
  await expect(page.getByText('Run it outside the app (copy the prompt)')).toBeVisible()
  // Either way, it can be marked as the last check before the next picks.
  const last = page.getByRole('checkbox', { name: 'My last check before my next picks' })
  await expect(last).not.toBeChecked()
  await last.check()
  await expect(last).toBeChecked()
  // Nothing scrolls sideways on a phone.
  const wide = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(wide).toBeLessThanOrEqual(375)
})

test('with no saved lists, the saved card offers no benchmark or checks to choose', async ({
  page,
}) => {
  await page.route('**/api/v1/picks/latest', (route) =>
    route.fulfill({ status: 404, json: { detail: 'No picks yet.' } }),
  )
  await page.route('**/api/v1/picks/performance?*', (route) =>
    route.fulfill({
      json: { benchmark: 'SPY', benchmark_name: 'S&P 500 (SPY)', scope: 'portfolio', items: [] },
    }),
  )
  await page.goto('/picks')
  const saved = page.locator('#saved-picks')
  await expect(saved.getByText('Lists of picks Claude makes for you are saved here.')).toBeVisible()
  await expect(saved.getByRole('group', { name: 'Compare saved picks with' })).toHaveCount(0)
  await expect(saved.getByRole('checkbox', { name: 'Include checks' })).toHaveCount(0)
})

test('saved picks are listed, and outside Claude is told it may search the web', async ({
  page,
}, info) => {
  // The seeded list, marked as one of a routine of lists, offers their whole history.
  await page.route('**/api/v1/picks/performance?*', async (route) => {
    const response = await route.fetch()
    const json = await response.json()
    for (const item of json.items) {
      item.recurring = true
      item.horizon_weeks = 26
    }
    return route.fulfill({ response, json })
  })
  await page.goto('/picks')

  const saved = page.locator('#saved-picks')
  await expect(saved.getByRole('heading', { name: 'Saved Claude’s Picks' })).toBeVisible()
  await expect(saved.locator('tbody tr')).toHaveCount(1)
  await expect(saved.getByRole('cell', { name: 'BRAVO, CHARL, BNDX' })).toBeVisible()
  // Under the Picks tab the saved lists show what finds, opens, and deletes one; how
  // they have done waits for the Performance tab.
  await expect(saved.getByRole('columnheader', { name: 'Made' })).toBeVisible()
  await expect(saved.getByRole('button', { name: 'Delete' })).toBeVisible()
  await expect(saved.getByRole('columnheader', { name: /^Return/ })).toHaveCount(0)
  await expect(saved.getByRole('group', { name: 'Compare saved picks with' })).toHaveCount(0)
  await expect(saved.locator('#picks-record')).toHaveCount(0)
  // The shown list's performance is a tab of its own.
  await saved.getByRole('button', { name: 'Performance tab' }).click()
  await expect(page.locator('#picks-performance')).toBeVisible()
  // The test server has no price keys, so the lists stay listed without their returns.
  await expect(saved.getByText(/could not be priced/)).toBeVisible()
  await expect(saved.getByRole('columnheader', { name: /^Return/ })).toBeVisible()
  // A choice made there is kept while another tab is open.
  await saved.getByRole('button', { name: 'Nasdaq-100' }).click()
  await page.getByRole('tab', { name: 'Saved Checks' }).click()
  await expect(saved.getByRole('group', { name: 'Compare saved picks with' })).toHaveCount(0)
  await page.getByRole('tab', { name: 'Performance' }).click()
  await expect(saved.getByRole('button', { name: 'Nasdaq-100' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await saved.getByRole('button', { name: 'S&P 500' }).click()

  // The track record of the chosen lists, with a month of days for its ratios.
  const stats = (sharpe: number) => ({
    trading_days: 25,
    max_drawdown: -0.04,
    volatility: 0.18,
    sharpe_ratio: sharpe,
    sortino_ratio: 1.6,
    beta: 1.1,
    alpha: 0.03,
    information_ratio: 0.4,
  })
  let asked: unknown = null
  await page.route('**/api/v1/picks/record', (route) => {
    asked = route.request().postDataJSON()
    return route.fulfill({
      json: {
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        lists: 1,
        measured: 1,
        beat_benchmark: 1,
        average_excess: 0.012,
        excess_spread: null,
        total_return: 0.05,
        benchmark_return: 0.038,
        picks: stats(1.2),
        benchmark_stats: { ...stats(0.9), beta: null, alpha: null, information_ratio: null },
        series: [],
        notice: null,
        average_turnover: 0.12,
        annual_turnover: 6.24,
      },
    })
  })
  const record = saved.locator('#picks-record')
  await record.getByRole('button', { name: 'None' }).click()
  await expect(record.getByText(/Tick lists above/)).toBeVisible()
  await record.getByRole('button', { name: /^All/ }).click()
  await expect(record.getByText('1 of 1')).toBeVisible()
  await expect(record.getByText('Sharpe ratio')).toBeVisible()
  await expect(record.getByText('1.20')).toBeVisible()
  // How much the lists traded: per list, and over a year at that pace.
  await expect(record.getByText('How Much the Lists Traded')).toBeVisible()
  await expect(record.getByText('12.0%', { exact: true })).toBeVisible()
  await expect(record.getByText('624%', { exact: true })).toBeVisible()
  await record.getByText('How Much the Lists Traded').scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-turnover-${info.project.name}.png` })
  expect(asked).toMatchObject({ benchmark: 'SPY' })

  // The whole history of the routine's holding period, beyond the lists shown.
  let history: URL | null = null
  await page.route('**/api/v1/picks/track-record?*', (route) => {
    history = new URL(route.request().url())
    return route.fulfill({
      json: {
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        lists: 3,
        measured: 3,
        beat_benchmark: 2,
        average_excess: 0.004,
        excess_spread: 0.01,
        total_return: 0.07,
        benchmark_return: 0.05,
        picks: stats(1.1),
        benchmark_stats: { ...stats(0.9), beta: null, alpha: null, information_ratio: null },
        series: [
          { date: '2026-06-12', picks: 0, benchmark: 0 },
          { date: '2026-06-19', picks: 0.03, benchmark: 0.02 },
          { date: '2026-06-26', picks: 0.07, benchmark: 0.05 },
        ],
        notice: null,
        first_made: '2026-06-14T15:00:00Z',
        twin: {
          lists: 3,
          total_return: 0.05,
          benchmark_return: 0.05,
          claude_return: 0.07,
          average_excess: 0.0,
          versus: 0.006,
          versus_each: [0.01, -0.002, 0.01],
          stats: { ...stats(0.8), beta: null, alpha: null, information_ratio: null },
          series: [
            { date: '2026-06-12', picks: 0, benchmark: 0 },
            { date: '2026-06-19', picks: 0.02, benchmark: 0.02 },
            { date: '2026-06-26', picks: 0.05, benchmark: 0.05 },
          ],
          average_turnover: 0.08,
          versus_interval: { mean: 0.006, low: -0.01, high: 0.022, t_stat: 1.6, count: 3 },
        },
        skill: {
          excess: { mean: 0.004, low: -0.008, high: 0.016, t_stat: 1.4, count: 3 },
          daily_excess: { mean: 0.06, low: -0.05, high: 0.17, t_stat: 1.1, count: 63 },
          sharpe: {
            sharpe: 1.1,
            benchmark_sharpe: 0.9,
            standard_error: 0.9,
            probabilistic: 0.59,
            trading_days: 63,
            days_needed: 900,
            weeks_more: 168,
          },
          beat: { share: 0.67, low: 0.21, high: 0.94 },
          alpha: null,
          spread_cost: 0.0012,
          excess_after_spreads: 0.0028,
          verdict:
            'At this pace, the record needs about 168 more weeks before its lead over SPY could be told apart from luck.',
        },
        ai_cost: {
          dollars: 7.5,
          lists: 2,
          uncounted: 1,
          yearly_dollars: 195,
          yearly_share: 0.0195,
          notice:
            '1 of the 3 lists adds nothing: made outside the app, where Claude is paid for by your Claude plan, or made before costs were kept.',
        },
        after_tax_return: 0.0412,
        tax_notice:
          '2 sales of positions held before the first list counted are left out of the estimated taxes, since their cost is unknown.',
      },
    })
  })
  const whole = record.getByRole('button', { name: /^Whole history, held/ })
  // Its "i" sits beside it, outside the button, before it is chosen.
  const about = record.getByRole('button', { name: 'About Whole history (your routine)' })
  await expect(about).toBeVisible()
  await about.click()
  await expect(page.getByText(/the same holding period as your newest one/)).toBeVisible()
  await page.keyboard.press('Escape')
  await whole.click()
  await expect(whole).toHaveAttribute('aria-pressed', 'true')
  await expect(record.getByText(/3 lists since Jun 14, 2026/)).toBeVisible()
  await expect(record.getByText('2 of 3')).toBeVisible()
  expect(history).not.toBeNull()
  expect(history!.searchParams.get('horizon_weeks')).toBe('26')
  expect(history!.searchParams.get('recurring_only')).toBe('true')
  // The return after estimated taxes, and what that estimate leaves out.
  await expect(record.getByText('After estimated taxes')).toBeVisible()
  await expect(record.getByText('+4.1%', { exact: true })).toBeVisible()
  await expect(record.getByText(/2 sales of positions held before/)).toBeVisible()
  await record.getByText('After estimated taxes').scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-taxes-${info.project.name}.png` })
  // What Claude cost for the lists made in the app.
  await expect(record.getByText('AI cost: $7.50, about 1.95% of the money a year')).toBeVisible()
  await expect(record.getByText(/1 of the 3 lists adds nothing/)).toBeVisible()
  await record.getByText(/^AI cost:/).scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-ai-cost-${info.project.name}.png` })
  // Whether the lead can be told from luck yet.
  await expect(record.getByRole('heading', { name: 'Skill or Luck' })).toBeVisible()
  await expect(record.getByText(/needs about 168 more weeks/)).toBeVisible()
  await expect(record.getByText('59%', { exact: true })).toBeVisible()
  await expect(record.getByText('95% range -1.0% to +2.2%')).toBeVisible()
  await record.getByRole('heading', { name: 'Skill or Luck' }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-skill-${info.project.name}.png` })
  // The score-only twin beside Claude's lists.
  await expect(record.getByText('Claude Versus the Score-Only Twin')).toBeVisible()
  await expect(record.getByText('+0.6%', { exact: true })).toBeVisible()
  await expect(record.getByText('Twin’s turnover per list')).toBeVisible()
  await record.getByText('Claude Versus the Score-Only Twin').scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-twin-${info.project.name}.png` })
  const wide = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(wide).toBeLessThanOrEqual(info.project.name === 'phone' ? 412 : 1280)
  await record.getByText(/3 lists since/).scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/record-history-${info.project.name}.png` })
  // Ticking lists again leaves the whole history.
  await record.getByRole('button', { name: /^All/ }).click()
  await expect(whole).toHaveAttribute('aria-pressed', 'false')

  await openMakePicks(page)
  await expect(page.locator('.action-bar')).toContainText('web search on')
  const web = page.getByRole('checkbox', { name: /Let Claude search the web/ })
  await expect(web).toBeChecked()
  await page.getByText('Use Claude outside the app, without API costs').click()
  await expect(page.getByText(/Turn on web search in that chat/)).toBeVisible()
  await web.uncheck()
  await expect(page.getByText(/tells Claude to use only PyQxel’s data/)).toBeVisible()
  await web.check()
})

test('a rebuild’s performance can count the whole portfolio or only Claude’s picks', async ({
  page,
}, info) => {
  const scopes: string[] = []
  // The test server has no price keys, so the lists come back priced here, as a rebuild.
  await page.route('**/api/v1/picks/performance?*', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    scopes.push(new URL(route.request().url()).searchParams.get('scope') ?? '')
    body.items = body.items.map((item: object) => ({ ...item, rebuild: true }))
    return route.fulfill({ response, json: { ...body, notice: null } })
  })
  await page.route('**/api/v1/picks/*/performance?*', (route) => {
    const scope = new URL(route.request().url()).searchParams.get('scope')
    scopes.push(`one:${scope}`)
    return route.fulfill({
      json: {
        id: '00000000-0000-0000-0000-000000000001',
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        start: '2026-11-20',
        as_of: '2026-11-27',
        ends_on: '2026-11-27',
        ended: true,
        total_return: scope === 'picks' ? 0.02 : 0.015,
        benchmark_return: 0.01,
        excess_return: scope === 'picks' ? 0.01 : 0.005,
        picks: [],
        series: [
          { date: '2026-11-20', picks: 0, benchmark: 0 },
          { date: '2026-11-27', picks: 0.02, benchmark: 0.01 },
        ],
        notice: null,
        stats: null,
        scope,
        rebuild: true,
        sales_return: -0.005,
        turnover: 0.18,
      },
    })
  })
  await signIn(page)
  await page.goto('/picks#picks-performance')

  const card = page.locator('#picks-performance')
  await expect(card.getByText('Sales added')).toBeVisible()
  await expect(card.getByText('-0.5%', { exact: true })).toBeVisible()
  // What share of the portfolio the plan traded.
  await expect(card.getByText('Planned turnover')).toBeVisible()
  await expect(card.getByText('18.0%', { exact: true })).toBeVisible()
  await card.getByText('Planned turnover').scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/turnover-${info.project.name}.png` })
  // The card's switch sets this list apart; the one for all stays as it was.
  await card.getByRole('button', { name: 'Claude’s picks only' }).click()
  await expect(card.getByText('Sales (left out)')).toBeVisible()
  expect(scopes).toContain('one:picks')
  const saved = page.locator('#saved-picks')
  const row = saved.getByRole('combobox', { name: /^What the list of / })
  await expect(row).toHaveValue('picks')
  await expect(saved.getByRole('button', { name: 'Whole portfolio' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )

  // One switch sets every list, clearing those set apart; a row can then differ again.
  await saved.getByRole('button', { name: 'Claude’s picks only' }).click()
  await expect(row).toHaveValue('picks')
  await saved.getByRole('button', { name: 'Whole portfolio' }).click()
  await expect(row).toHaveValue('portfolio')
  await expect(card.getByText('Sales added')).toBeVisible()
  await row.selectOption('picks')
  await expect(card.getByText('Sales (left out)')).toBeVisible()

  // Left as the other tests expect it.
  await saved.getByRole('button', { name: 'Whole portfolio' }).click()
  await expect(row).toHaveValue('portfolio')
})

test('one list can be measured to the next open, and its orders against market buys', async ({
  page,
}) => {
  const asked: string[] = []
  // The test server has no price keys, so the list comes back priced here.
  await page.route('**/api/v1/picks/*/performance?*', (route) => {
    const on = new URL(route.request().url()).searchParams.get('through_next_open') === 'true'
    asked.push(on ? 'on' : 'off')
    return route.fulfill({
      json: {
        id: '00000000-0000-0000-0000-000000000001',
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        start: '2026-11-20',
        as_of: on ? '2026-11-30' : '2026-11-27',
        ends_on: '2026-11-27',
        ended: true,
        total_return: on ? 0.025 : 0.02,
        benchmark_return: 0.01,
        excess_return: on ? 0.015 : 0.01,
        picks: [
          {
            symbol: 'BRAVO',
            weight: 0.5,
            gain: 0.03,
            contribution: 0.015,
            status: 'held',
            switched_to: 'CHARL',
            added_to_pick: true,
            note: 'It opened above its switch, so its money was added to CHARL.',
          },
        ],
        series: [
          { date: '2026-11-20', picks: 0, benchmark: 0 },
          { date: '2026-11-27', picks: 0.02, benchmark: 0.01 },
          ...(on ? [{ date: '2026-11-30', picks: 0.025, benchmark: 0.01 }] : []),
        ],
        notice: null,
        stats: null,
        scope: 'portfolio',
        rebuild: false,
        order_cost: -0.004,
        idle_money: 0.25,
        idle_sessions: 1,
        order_review: '- BRAVO, limit $48.25: It opened above its switch.',
        through_next_open: on,
        next_open: on ? '2026-11-30' : null,
      },
    })
  })
  await page.goto('/picks#picks-performance')

  const card = page.locator('#picks-performance')
  await expect(card.getByText('Orders vs. market buys')).toBeVisible()
  await expect(card.getByText('-0.4%', { exact: true })).toBeVisible()
  await expect(card.getByText('25%', { exact: true })).toBeVisible()
  await expect(card.getByText('for 1 session')).toBeVisible()
  await expect(card.getByText('→ added to CHARL')).toBeVisible()
  const box = card.getByRole('checkbox', { name: 'Include the move to the next open' })
  // Both screen widths share the seeded account, so start from a known choice.
  await box.uncheck()
  await expect(card.getByText('Tracked until (ended)')).toBeVisible()
  await expect(card.getByText(/tracking stopped then/)).toBeVisible()
  await box.check()
  await expect(card.getByText('Tracked to the open of')).toBeVisible()
  expect(asked).toContain('on')
  // Measured to the open, not stopped at the period's end, and that point named for it.
  await expect(card.getByText(/measured to the Nov 30 open/)).toBeVisible()
  await card.getByRole('button', { name: 'Table' }).click()
  await expect(card.getByRole('cell', { name: 'Nov 30 open' })).toBeVisible()
  await card.getByRole('button', { name: 'Chart' }).click()

  // Remembered for this list after a reload.
  await page.reload()
  await expect(
    page.locator('#picks-performance').getByRole('checkbox', {
      name: 'Include the move to the next open',
    }),
  ).toBeChecked()
  // The saved lists' track record never offers it.
  await expect(
    page.locator('#saved-picks').getByRole('checkbox', { name: /next open/ }),
  ).toHaveCount(0)

  // Left as the other tests expect it, once the account has the choice.
  const saved = page.waitForResponse(
    (response) =>
      response.url().includes('/api/v1/me/saved') && response.request().method() === 'PUT',
  )
  await page
    .locator('#picks-performance')
    .getByRole('checkbox', { name: 'Include the move to the next open' })
    .uncheck()
  await expect(page.locator('#picks-performance').getByText('Tracked until (ended)')).toBeVisible()
  expect((await saved).ok()).toBe(true)
})

test('what is entered follows the account to another browser', async ({ page, browser }) => {
  await page.goto('/picks/new')
  const saved = page.waitForResponse(
    (response) =>
      response.url().includes('/api/v1/me/saved') && response.request().method() === 'PUT',
  )
  await page.getByRole('textbox', { name: 'Anything else' }).fill('dividends, please')
  expect((await saved).ok()).toBe(true)

  // A new browser, with nothing stored but the sign-in.
  const other = await browser.newContext()
  const fresh = await other.newPage()
  await signIn(fresh)
  await fresh.goto('/picks/new')
  await expect(fresh.getByRole('textbox', { name: 'Anything else' })).toHaveValue(
    'dividends, please',
  )
  // Left as the other tests expect it.
  const cleared = fresh.waitForResponse(
    (response) =>
      response.url().includes('/api/v1/me/saved') && response.request().method() === 'PUT',
  )
  await fresh.getByRole('textbox', { name: 'Anything else' }).fill('')
  await cleared
  await other.close()
})

test('one switch turns off the warnings before every page spends requests', async ({ page }) => {
  await signIn(page)
  await page.goto('/settings#plan-usage')
  const all = page.getByRole('checkbox', { name: 'Warn me before a page spends my keys’ requests' })
  const each = page.getByRole('checkbox', { name: /^Ask before loading / })
  await expect(each).toHaveCount(3)

  await all.uncheck()
  for (const box of await each.all()) await expect(box).not.toBeChecked()

  await each.first().check()
  await expect(all).not.toBeChecked() // Some ask and some do not.
  await all.check()
  for (const box of await each.all()) await expect(box).toBeChecked()
})

test('a list’s performance shows its score-only twin beside it', async ({ page }, info) => {
  const performance = {
    id: '00000000-0000-0000-0000-000000000001',
    benchmark: 'SPY',
    benchmark_name: 'S&P 500 (SPY)',
    start: '2026-11-16',
    as_of: '2026-11-20',
    ends_on: '2026-11-20',
    ended: true,
    total_return: 0.03,
    benchmark_return: 0.01,
    excess_return: 0.02,
    picks: [],
    series: [],
    notice: null,
    stats: null,
    scope: 'portfolio',
    rebuild: false,
    through_next_open: false,
    next_open: null,
  }
  await page.route('**/api/v1/picks/*/performance?*', (route) =>
    route.fulfill({ json: performance }),
  )
  await page.route('**/api/v1/picks/*/twin?*', (route) =>
    route.fulfill({
      json: {
        claude_return: 0.03,
        versus: 0.018,
        performance: {
          ...performance,
          total_return: 0.012,
          turnover: 0.08,
          picks: [
            { symbol: 'BIG', name: 'Big Inc.', weight: 0.6, gain: 0.02, bought: true },
            { symbol: 'CHEAP', name: 'Cheap Inc.', weight: 0.4, gain: 0.0, bought: true },
          ],
        },
      },
    }),
  )
  await page.goto('/picks#picks-performance')
  const card = page.locator('#picks-twin')
  await expect(card.getByText('Claude versus the twin')).toBeVisible()
  await expect(card.getByText('+1.8%', { exact: true })).toBeVisible()
  await expect(card.getByText('Claude +3.0%')).toBeVisible()
  await expect(card.getByRole('cell', { name: 'BIG' })).toBeVisible()
  await expect(card.getByRole('button', { name: /about/i }).first()).toBeVisible()
  await card.scrollIntoViewIfNeeded()
  await card.screenshot({ path: `test-results/twin-${info.project.name}.png` })
})

test('a list’s performance that carries its twin is not asked for the twin again', async ({
  page,
}) => {
  const performance = {
    id: '00000000-0000-0000-0000-000000000001',
    benchmark: 'SPY',
    benchmark_name: 'S&P 500 (SPY)',
    start: '2026-11-16',
    as_of: '2026-11-18',
    ends_on: '2026-11-20',
    ended: false,
    total_return: 0.03,
    benchmark_return: 0.01,
    excess_return: 0.02,
    picks: [],
    series: [],
    notice: null,
    stats: null,
    scope: 'portfolio',
    rebuild: false,
    through_next_open: false,
    next_open: null,
  }
  await page.route('**/api/v1/picks/*/performance?*', (route) =>
    route.fulfill({
      json: {
        ...performance,
        twin: {
          claude_return: 0.03,
          versus: 0.025,
          performance: {
            ...performance,
            total_return: 0.005,
            picks: [{ symbol: 'STEADY', name: 'Steady Co.', weight: 1, gain: 0.005 }],
          },
        },
      },
    }),
  )
  const asked: string[] = []
  await page.route('**/api/v1/picks/*/twin?*', (route) => {
    asked.push(route.request().url())
    return route.fulfill({ status: 500, json: { detail: 'Not asked when carried.' } })
  })
  await page.goto('/picks#picks-performance')
  const card = page.locator('#picks-twin')
  await expect(card.getByText('+2.5%', { exact: true })).toBeVisible()
  await expect(card.getByRole('cell', { name: 'STEADY' })).toBeVisible()
  expect(asked).toEqual([])
})

test('a list’s chart zooms to any stretch and measures a drag between two days', async ({
  page,
}, info) => {
  // Sixty trading days, rising steadily, against a benchmark rising half as fast.
  const series: { date: string; picks: number; benchmark: number }[] = []
  const day = new Date('2026-09-01T12:00:00Z')
  while (series.length < 60) {
    if (day.getUTCDay() % 6 !== 0)
      series.push({
        date: day.toISOString().slice(0, 10),
        picks: series.length * 0.001,
        benchmark: series.length * 0.0005,
      })
    day.setUTCDate(day.getUTCDate() + 1)
  }
  await page.route('**/api/v1/picks/*/performance?*', (route) =>
    route.fulfill({
      json: {
        id: '00000000-0000-0000-0000-000000000001',
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        start: series[0]!.date,
        as_of: series.at(-1)!.date,
        ends_on: '2027-03-01',
        ended: false,
        total_return: 0.059,
        benchmark_return: 0.0295,
        excess_return: 0.0295,
        picks: [],
        series,
        notice: null,
        stats: null,
        scope: 'portfolio',
        rebuild: false,
        through_next_open: false,
        next_open: null,
      },
    }),
  )
  await page.goto('/picks#picks-performance')
  const card = page.locator('#picks-performance')
  await expect(card.getByText('Drag across the chart to measure')).toBeVisible()

  // A quick choice zooms to the last week and measures it: five days of 0.1% steps.
  await card.getByRole('button', { name: 'Last week' }).click()
  await expect(card.getByText(/^Shown:/)).toBeVisible()
  const readout = card.locator('.span-readout')
  await expect(readout.getByText('+$50.00 (+0.47%)')).toBeVisible()
  await expect(readout.getByText('+$25.00 (+0.24%)')).toBeVisible()
  // The axis names the days shown, not the list's first days.
  await expect(card.locator('.chart text', { hasText: /^Nov 1\d, 2026$/ }).first()).toBeAttached()
  await expect(card.locator('.chart text', { hasText: 'Sep 1, 2026' })).toHaveCount(0)
  await page.screenshot({ path: `test-results/zoom-week-${info.project.name}.png` })

  // Back to the whole period, then a drag across the chart measures without zooming.
  await card.getByRole('button', { name: 'Show all' }).click()
  await expect(card.getByText(/^Shown:/)).toHaveCount(0)
  await expect(card.getByRole('button', { name: 'Last week' })).toHaveAttribute(
    'aria-pressed',
    'false',
  )
  // Neither a one-day choice nor a whole-period one is offered: "Show all" goes back.
  await expect(card.getByRole('button', { name: 'Last trading day' })).toHaveCount(0)
  await expect(card.getByRole('button', { name: 'Whole period' })).toHaveCount(0)
  const chart = card.locator('.chart')
  // The drag needs the whole chart on screen, clear of a phone's header.
  await chart.evaluate((el) => el.scrollIntoView({ block: 'center' }))
  const box = (await chart.boundingBox())!
  const y = box.y + box.height * 0.4
  // Within the plotted area: on a phone the axis labels take the chart's first fifth.
  await page.mouse.move(box.x + box.width * 0.35, y)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.45, y, { steps: 5 })
  await page.mouse.move(box.x + box.width * 0.55, y, { steps: 5 })
  await page.mouse.up()
  await expect(card.getByText(/^Measured:/)).toBeVisible()
  await expect(card.getByRole('button', { name: 'Show all' })).toHaveCount(0)
  await page.screenshot({ path: `test-results/measure-${info.project.name}.png` })

  // The marked stretch can be zoomed to, and the measure cleared with Esc.
  await card.getByRole('button', { name: 'Zoom to this' }).click()
  await expect(card.getByText(/^Shown:/)).toBeVisible()
  await expect(card.getByRole('button', { name: 'Show all' })).toBeVisible()
  await chart.click({ position: { x: box.width * 0.3, y: box.height * 0.4 } })
  await page.mouse.move(box.x + box.width * 0.3, y)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.5, y, { steps: 5 })
  await page.mouse.up()
  await expect(card.getByText(/^Measured:/)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(card.getByText(/^Shown:/)).toBeVisible()
})

test('Claude’s Picks offer only the waits that gather more, then all data, each with its time', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  await signIn(page)
  await page.goto('/picks/new')
  // The wait is in view before the options are opened, each choice named by its time.
  const wait = page.getByRole('combobox', { name: 'Wait for more data' })
  await expect(wait).toBeVisible()
  // The test server has no Finnhub key and few stocks: waiting gathers nothing more, so
  // the one choice offered is all of it, though five minutes is the stored choice.
  await expect(wait.locator('option')).toHaveCount(1)
  await expect(wait).toHaveValue('-1')
  await expect(wait.locator('option').first()).toHaveText(
    /^All data \(about \d+ (seconds|minutes)\)$/,
  )
  // Under it, the whole run's time: the data, then Claude's writing, which the wait leaves out.
  await expect(page.getByText(/^In all, about \d+ (seconds|minutes) in the app: /)).toContainText(
    'for Claude to write',
  )
  await expect(page.getByText(/^In all, /)).toContainText('Outside the app')
  // The "i" says what each wait would gather, the likeliest picks first.
  await page.getByRole('button', { name: 'About Time to gather data' }).click()
  const tip = page.getByRole('tooltip')
  await expect(tip).toContainText('All data')
  await expect(tip).toContainText('Likeliest picks: news for')
  await expect(tip).toContainText('full company articles')
  await page.keyboard.press('Escape')
})

test('all the data past the hour is gathered in the background, with consent', async ({
  page,
}, info) => {
  await signIn(page)
  await page.addInitScript(() =>
    localStorage.setItem('pyqxel.providerKeys', JSON.stringify({ anthropic: 'sk-ant-test' })),
  )
  // A slow Finnhub plan: everything takes two hours, so the list is made in the background.
  const group = {
    name: 'Likeliest picks',
    stocks: 30,
    with_news: 12,
    with_signals: 30,
    articles_each: 1,
    headlines_each: 5,
  }
  const plan = (wait: number, estimated: number, news: number, complete: boolean) => ({
    wait_seconds: wait,
    minutes: Math.max(1, wait / 60),
    groups: [{ ...group, with_news: news }],
    articles: news,
    headlines: news * 5,
    market_articles: 4,
    market_headlines: 20,
    calendar_days: 90,
    full_calendar_days: 90,
    complete,
    adds: true,
    estimated_seconds: estimated,
  })
  await page.route('**/api/v1/picks/wait-plans', (route) =>
    route.fulfill({
      json: {
        per_minute: 5,
        choices: [plan(0, 20, 2, false), plan(300, 290, 12, false)],
        full: plan(7200, 7100, 30, true),
        writing_seconds: 300,
      },
    }),
  )
  let asked: { kind?: string } | null = null
  let state: Record<string, unknown> = { available: true, state: 'none' }
  await page.route('**/api/v1/picks/background', async (route) => {
    if (route.request().method() === 'POST') {
      asked = route.request().postDataJSON()
      state = {
        available: true,
        state: 'running',
        kind: asked?.kind ?? 'picks',
        started_at: new Date().toISOString(),
        estimated_seconds: 7400,
      }
    }
    await route.fulfill({ json: state })
  })
  // What the prompt was built with, as the server kept it, whatever this form says.
  await page.route('**/api/v1/picks/background/request', (route) =>
    route.fulfill({
      json: {
        profile: { horizon: { years: 0, months: 0, weeks: 1 }, notes: 'Favor quality.' },
        holdings_portfolios: [1],
        rebuild: true,
        cash_available: 68.25,
        untaxed_portfolios: [1],
        extra_context: 'A handoff.',
      },
    }),
  )
  await page.route('**/api/v1/picks/background/prompt', (route) =>
    route.fulfill({
      json: {
        prompt: '# Claude’s Picks, with all the data',
        filename: 'pyqxel-claudes-picks-prompt.md',
        prompt_tokens: 50000,
        tokens_counted: false,
        context: {},
      },
    }),
  )
  await page.goto('/picks/new')
  const wait = page.getByRole('combobox', { name: 'Wait for more data' })
  await expect(wait.locator('option')).toHaveText([
    'About 20 seconds, news for 2 of 30 stocks',
    'About 5 minutes, news for 12 of 30 stocks',
    'All data, in the background (about 2 hours)',
  ])
  await wait.selectOption({ label: 'All data, in the background (about 2 hours)' })
  await expect(page.getByText(/^In all, about 2 hours, longer than a run in the app/)).toBeVisible()
  // The bar offering it stays where it is, rather than following the page.
  await expect(page.locator('.action-bar')).toHaveCSS('position', 'static')
  const start = page.getByRole('button', { name: 'Make picks in the background' })
  await expect(start).toBeDisabled()
  // Which path each consent is for, and where to go instead for Claude outside the app.
  const inApp = page.locator('.card.background-consent')
  await expect(inApp).toContainText('In the app: Claude writes the list on your Anthropic key')
  await expect(inApp.getByRole('link', { name: 'Use Claude outside the app' })).toBeVisible()
  await page.getByRole('checkbox', { name: /Keep my Anthropic and market data keys/ }).check()
  await page.locator('.action-bar').screenshot({ path: info.outputPath('background.png') })
  await page
    .locator('.card.background-consent')
    .screenshot({ path: info.outputPath('consent.png') })
  await start.click()
  await expect(page).toHaveURL(/\/picks$/)
  await expect(
    page.getByText(/Gathering all the data for your picks in the background/),
  ).toBeVisible()
  expect(asked).toMatchObject({ request: { wait_seconds: 7200 } })

  // The prompt for Claude outside the app is built in the background too, the same way.
  state = { available: true, state: 'none' }
  await page.goto('/picks/new#outside-claude')
  const outside = page.locator('#outside-claude')
  const get = outside.getByRole('button', { name: 'Get the prompt built in the background' })
  await expect(get).toBeDisabled()
  await expect(outside.getByRole('list', { name: 'The steps outside the app' })).toContainText(
    'build the prompt in the background',
  )
  await expect(outside.locator('.background-consent')).toContainText(
    'For Claude outside the app: PyQxel builds the prompt',
  )
  await outside.screenshot({ path: info.outputPath('outside.png') })
  await outside
    .getByRole('checkbox', { name: /Keep my market data keys \(not my Anthropic key\)/ })
    .check()
  await outside.getByRole('button', { name: 'Build the prompt in the background' }).click()
  expect(asked).toMatchObject({ kind: 'prompt', request: { wait_seconds: 7200 } })
  await expect(outside.getByText(/It appears here when it is ready/)).toBeVisible()
  await page.goto('/picks')
  await expect(page.getByText(/Gathering all the data for your prompt/)).toBeVisible()
  state = { ...state, state: 'done', prompt_ready: true, finished_at: new Date().toISOString() }
  await page.reload()
  await page.getByRole('link', { name: 'Get it under Use Claude outside the app' }).click()
  await get.click()
  await expect(outside.getByLabel('Prompt for Claude')).toHaveValue(/with all the data/)
  // Once the prompt is taken, Your Picks no longer says it is ready.
  await page.goto('/picks')
  await expect(page.locator('#saved-picks')).toBeVisible()
  await expect(page.getByText(/Your prompt with all the data is ready/)).toHaveCount(0)

  // With the form changed since, the built prompt is still offered, or a new one instead.
  await page.goto('/picks/new')
  await wait.selectOption({ index: 1 })
  await page.goto('/picks/new#outside-claude')
  await expect(outside.getByText(/Your prompt built in the background is ready/)).toBeVisible()
  await expect(get).toBeEnabled()
  const holds = outside.getByLabel('What the prompt holds')
  await expect(holds).toContainText('sales tax-free and $68.25 cash to trade')
  await expect(holds).toContainText('“Favor quality.”')
  await expect(holds).toContainText('included')
  await expect(outside.locator('.prompt-holds p')).toContainText('the holding period')
  await outside.screenshot({ path: info.outputPath('built.png') })
  await outside.getByRole('button', { name: 'Make a new prompt from the form instead' }).click()
  await expect(outside.getByRole('button', { name: 'Get the prompt', exact: true })).toBeEnabled()
  await outside.getByRole('button', { name: 'Use the one built in the background' }).click()
  await expect(get).toBeEnabled()

  // A later run's note shows again, and Dismiss ends it.
  state = { ...state, finished_at: new Date().toISOString(), created_at: new Date().toISOString() }
  await page.goto('/picks')
  const ready = page.getByText(/Your prompt with all the data is ready/)
  await expect(ready).toBeVisible()
  await page
    .getByRole('status')
    .filter({ hasText: 'Your prompt with all the data is ready' })
    .screenshot({ path: info.outputPath('ready.png') })
  await page
    .getByRole('status')
    .filter({ hasText: 'Your prompt with all the data is ready' })
    .getByRole('button', { name: 'Dismiss' })
    .click()
  await expect(ready).toHaveCount(0)
  await page.reload()
  await expect(page.locator('#saved-picks')).toBeVisible()
  await expect(ready).toHaveCount(0)

  // Left as the other tests expect.
  await page.goto('/picks/new')
  await wait.selectOption({ index: 1 })
  await expect(page.locator('.action-bar')).toHaveCSS('position', 'sticky')
})

test('picks take added context, and can be kept past the period as a recurring plan', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  await page.goto('/picks/new')
  const context = page.getByLabel('Additional context (optional)')
  await context.fill('A research note on BRAVO.')
  await expect(page.getByText('25 of 60,000 characters')).toBeVisible()

  await page.getByLabel('Let Claude keep picks past the holding period when that is best').check()
  await page.getByLabel('I will make new picks each period (recurring)').check()
  await page.reload()
  await expect(page.getByLabel('Additional context (optional)')).toHaveValue(
    'A research note on BRAVO.',
  )
  await expect(page.getByLabel('I will make new picks each period (recurring)')).toBeChecked()

  // Left as the other tests expect it.
  await page.getByRole('button', { name: 'Clear' }).click()
  await page.getByLabel('Let Claude keep picks past the holding period when that is best').uncheck()
})

test('a recurring list sizes its stocks by risk by default, and the choice is sent', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'The form is kept between runs; once is enough.')
  await page.goto('/picks/new')
  const byRisk = page.getByRole('button', { name: 'By risk' })
  const claudes = page.getByRole('button', { name: 'As Claude weighs them' })
  const keep = page.getByLabel('Let Claude keep picks past the holding period when that is best')
  // Other tests leave the form as they need it: start from a list that is not recurring.
  await keep.uncheck()
  await expect(claudes).toHaveAttribute('aria-pressed', 'true')
  await keep.check()
  await page.getByLabel('I will make new picks each period (recurring)').check()
  await expect(byRisk).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('button', { name: 'About Stock sizes' })).toBeVisible()

  // Left unchosen, the server's default (by risk, for a recurring list) is asked for.
  await claudes.click()
  await expect(claudes).toHaveAttribute('aria-pressed', 'true')
  await page.getByText('Use Claude outside the app, without API costs').click()
  const sent = page.waitForRequest((request) => request.url().endsWith('/picks/prompt'))
  await page.getByRole('button', { name: 'Get the prompt', exact: true }).click()
  expect((await sent).postDataJSON()).toMatchObject({ profile: { sizing: 'claude' } })

  // Left as the other tests expect it: not recurring, Claude's weights.
  await page.getByLabel('Let Claude keep picks past the holding period when that is best').uncheck()
  await expect(claudes).toHaveAttribute('aria-pressed', 'true')
})

test('the news articles can be written up in Claude outside the app, batch by batch', async ({
  page,
}, info) => {
  // The test server reaches no news provider, so the prompt's article batches are added
  // to its real answer here; counting and completing them go to the real API. Two stocks
  // of 60 articles each take two chats, each stock whole in one.
  const link = (n: number) => `https://news.example.com/story/${n}`
  const group = (name: string, start: number) => ({
    name,
    count: 60,
    links: Array.from({ length: 62 }, (_, i) => i).map((i) => ({
      link: link(start + i),
      publisher: 'Wire',
      sentiment: i % 2 ? 'negative' : 'positive',
      headline: `${name} story ${i}`,
      published_at: '2026-12-16T14:00:00Z',
      rank: i,
      first: i < 60,
    })),
  })
  const groups = [group('BRAVO', 0), group('CHARL', 100)]
  const jobs = [
    { kind: 'company', each: 2, first_groups: 0, first_each: 0, max_chars: 1000, groups },
  ]
  const batches = groups.map((g, index) => ({
    number: index + 1,
    of: 2,
    asked: 60,
    groups: [{ name: g.name, count: 60, links: g.links.map((l) => l.link) }],
    prompt: `# News articles to write up: batch ${index + 1} of 2`,
    filename: `pyqxel-articles-batch-${index + 1}-of-2-prompt.md`,
  }))
  let asked: unknown = null
  await page.route('**/api/v1/picks/prompt', async (route) => {
    asked = route.request().postDataJSON()
    const response = await route.fetch()
    const json = await response.json()
    const outside_articles = { jobs, batches, asked: 120, pending: true }
    return route.fulfill({ response, json: { ...json, outside_articles } })
  })
  let completed: unknown = null
  await page.route('**/api/v1/picks/articles/import', async (route) => {
    completed = route.request().postDataJSON()
    await route.continue()
  })
  await page.goto('/picks/new')
  await page.getByText('Use Claude outside the app, without API costs').click()
  const outside = page.locator('#outside-claude')
  const choice = outside.getByRole('group', { name: 'Write up the news articles' })
  const there = choice.getByRole('button', { name: 'In Claude outside the app' })
  // With no Anthropic key, outside the app is offered first, and the key says why not.
  await expect(there).toHaveAttribute('aria-pressed', 'true')
  await choice.getByRole('button', { name: 'On my Anthropic key' }).click()
  await expect(outside.getByText(/the prompt would have headlines only/)).toBeVisible()
  await there.click()
  await expect(
    outside.getByRole('button', { name: 'About Who writes up the articles' }),
  ).toBeVisible()

  await outside.getByRole('button', { name: 'Get the prompt', exact: true }).click()
  await expect(outside.getByText('First, the news articles: 2 chats in Sonnet')).toBeVisible()
  expect(asked).toMatchObject({ outside_articles: true })
  // The main prompt waits for the articles.
  await expect(outside.getByRole('button', { name: 'Copy prompt' })).toHaveCount(0)
  await expect(outside.getByRole('button', { name: 'Save picks' })).toHaveCount(0)
  await expect(outside.getByText(/60 articles for BRAVO; about/)).toBeVisible()
  await expect(outside.getByRole('button', { name: 'Copy batch 2' })).toBeVisible()

  await expect(outside.getByText(/You can run every batch at once/)).toBeVisible()
  const answer = outside.getByLabel('Claude’s answer to batch 1')
  await answer.fill(
    `=== ${link(0)}\nBRAVO beat estimates and raised its outlook for 2027.\n=== ${link(1)}\nUNREADABLE\n=== ${link(2)}\nUNREADABLE: rate limited\n=== ${link(3)}\nUNREADABLE: rate limited\n=== END`,
  )
  await expect(
    outside.getByText('Found 1 of 60 write-ups. Fewer than asked for BRAVO.'),
  ).toBeVisible()
  // Links claude.ai's limit kept it from are counted, and a batch well short may be run again.
  const limited = outside.getByText(
    /^2 links met claude\.ai’s limit on opening pages; no backup was left to cover them\. This batch is well short/,
  )
  await expect(limited).toBeVisible()
  await expect(
    outside.getByRole('button', { name: 'About Links not opened: claude.ai’s limit' }),
  ).toBeVisible()
  await outside.locator('.outside-articles').screenshot({ path: info.outputPath('limited.png') })
  // Pasted again, whole: a backup takes the place of the page that could not be read.
  const whole = [0, ...Array.from({ length: 59 }, (_, i) => i + 2)]
    .map((n) => `=== ${link(n)}\nWrite-up ${n} of the story, with its figures.`)
    .join('\n')
  await answer.fill(`${whole}\n=== ${link(1)}\nUNREADABLE\n=== END\nWrote 60 of 60.`)
  await expect(outside.getByText('Found 60 of 60 write-ups.')).toBeVisible()
  await expect(limited).toHaveCount(0)
  await expect(
    outside.getByText('Batch 2 has no answer: those stocks will have headlines only.'),
  ).toBeVisible()
  // A reload keeps what was pasted for the same batches until the main prompt is built.
  await page.reload()
  await page.getByText('Use Claude outside the app, without API costs').click()
  await outside.getByRole('button', { name: 'Get the prompt', exact: true }).click()
  await expect(answer).toHaveValue(/Wrote 60 of 60/)
  await expect(outside.getByText('Found 60 of 60 write-ups.')).toBeVisible()
  await outside.locator('.outside-articles').screenshot({ path: info.outputPath('articles.png') })
  const wide = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(wide).toBeLessThanOrEqual(info.project.name === 'phone' ? 412 : 1280)

  await outside.getByRole('button', { name: 'Build the main prompt' }).click()
  await expect(outside.getByRole('button', { name: 'Copy prompt' })).toBeVisible()
  // Each answer goes with the groups its batch listed, so it is read against them.
  expect(completed).toMatchObject({ jobs, answers: [{ number: 1, groups: batches[0].groups }] })
  // The seeded prompt holds none of these headlines, so none of the write-ups is in it.
  await expect(
    outside.getByText(
      'The main prompt holds 0 of the 120 article write-ups asked for. Batch 2 was skipped: those stocks have headlines only.',
    ),
  ).toBeVisible()
  await outside.getByRole('button', { name: 'Back to the articles' }).click()
  await expect(outside.getByLabel('Claude’s answer to batch 1')).toHaveValue(/Wrote 60 of 60/)
})

test('a stock report’s prompt leaves its articles for Claude to read in the same chat', async ({
  page,
}, info) => {
  // The test server reaches no market data, so the report's prompt is stood in for.
  let asked: unknown = null
  await page.route('**/api/v1/stocks/*/analysis/prompt', (route) => {
    asked = route.request().postDataJSON()
    return route.fulfill({
      json: {
        prompt: '# A report prompt\n\n## News articles to read first\n',
        filename: 'pyqxel-ALFA-thesis-1y-prompt.md',
        context: { ticker: { symbol: 'ALFA' } },
        articles_to_read: 30,
      },
    })
  })
  await page.goto('/stocks/ALFA#ai-report')
  const panel = page.locator('#ai-report')
  await panel.locator('.external-claude summary').click()
  const choice = panel.getByRole('group', { name: 'Read the news articles' })
  // Outside the app is the default, so getting the prompt costs nothing on the key.
  await expect(choice.getByRole('button', { name: 'In Claude outside the app' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await expect(panel.getByRole('button', { name: 'About Who reads the articles' })).toBeVisible()

  await panel.getByRole('button', { name: 'Get the prompt', exact: true }).click()
  await expect(panel.getByRole('button', { name: 'Copy prompt' })).toBeVisible()
  expect(asked).toMatchObject({ outside_articles: true })
  await expect(
    panel.getByText(/Claude reads 30 news articles itself in the same chat/),
  ).toBeVisible()
  await panel.locator('.external-claude').screenshot({ path: info.outputPath('report.png') })
  const wide = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(wide).toBeLessThanOrEqual(info.project.name === 'phone' ? 412 : 1280)
})

test('a review’s articles can be written up in Claude outside the app first', async ({
  page,
}, info) => {
  // The seeded holdings have no prices, so the review's prompt and its completion are
  // stood in for; counting an answer goes to the real API.
  const link = (n: number) => `https://news.example.com/review/${n}`
  const links = [0, 1, 2].map((i) => ({
    link: link(i),
    publisher: 'Wire',
    sentiment: i % 2 ? 'negative' : 'positive',
    headline: `ALFA story ${i}`,
    published_at: '2026-12-16T14:00:00Z',
    rank: i,
    first: i < 2,
  }))
  const jobs = [
    {
      kind: 'company',
      each: 2,
      first_groups: 0,
      first_each: 0,
      max_chars: 4000,
      groups: [{ name: 'ALFA', count: 2, links }],
    },
  ]
  const batch = {
    number: 1,
    of: 1,
    asked: 2,
    groups: [{ name: 'ALFA', count: 2, links: links.map((l) => l.link) }],
    prompt: '# News articles to write up: batch 1 of 1',
    filename: 'pyqxel-articles-batch-1-of-1-prompt.md',
  }
  const exported = {
    prompt: '# A review prompt, headlines only',
    filename: 'pyqxel-portfolio-review-1y-prompt.md',
    context: { period: '1y' },
    outside_articles: { jobs, batches: [batch], asked: 2, pending: true },
  }
  let asked: unknown = null
  await page.route('**/api/v1/portfolio/analysis/prompt', (route) => {
    asked = route.request().postDataJSON()
    return route.fulfill({ json: exported })
  })
  let completed: unknown = null
  await page.route('**/api/v1/portfolio/analysis/articles/import', (route) => {
    completed = route.request().postDataJSON()
    return route.fulfill({
      json: {
        ...exported,
        prompt: '# A review prompt, with the write-ups',
        outside_articles: {
          ...exported.outside_articles,
          batches: [{ ...batch, found: 1 }],
          pending: false,
          found: 1,
          skipped: [],
        },
      },
    })
  })
  // A review needs priced holdings, which the test server cannot price: weights stand in.
  await page.route('**/api/v1/portfolio/holdings?*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const json = await response.json()
    const holdings = json.holdings.map((h: object) => ({ ...h, weight: 1 / json.holdings.length }))
    return route.fulfill({ response, json: { ...json, holdings } })
  })
  await page.goto('/portfolio')
  await openPortfolio(page, 1)
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const review = page.locator('#ai-review')
  await review.locator('.external-claude summary').click()
  const choice = review.getByRole('group', { name: 'Write up the news articles' })
  await expect(choice.getByRole('button', { name: 'In Claude outside the app' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await expect(
    review.getByRole('button', { name: 'About Who writes up the articles' }),
  ).toBeVisible()

  await review.getByRole('button', { name: 'Get the prompt', exact: true }).click()
  await expect(review.getByText('First, the news articles: one chat in Sonnet')).toBeVisible()
  expect(asked).toMatchObject({ outside_articles: true })
  await expect(review.getByRole('button', { name: 'Copy prompt' })).toHaveCount(0)
  await review
    .getByLabel('Claude’s answer to batch 1')
    .fill(
      `=== ${link(0)}\nALFA beat estimates and raised its outlook for 2027.\n=== ${link(1)}\nUNREADABLE\n=== END`,
    )
  await expect(review.getByText('Found 1 of 2 write-ups. Fewer than asked for ALFA.')).toBeVisible()
  await review.locator('.outside-articles').screenshot({ path: info.outputPath('review.png') })
  const wide = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(wide).toBeLessThanOrEqual(info.project.name === 'phone' ? 412 : 1280)

  await review.getByRole('button', { name: 'Build the main prompt' }).click()
  await expect(review.getByRole('button', { name: 'Copy prompt' })).toBeVisible()
  expect(completed).toMatchObject({ jobs, answers: [{ number: 1 }], context: { period: '1y' } })
  await expect(
    review.getByText('The main prompt holds 1 of the 2 article write-ups asked for.'),
  ).toBeVisible()
})

test('the prompt is offered once the wait plans say how much data it needs', async ({
  page,
}, info) => {
  let release = () => {}
  const held = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/v1/picks/wait-plans', async (route) => {
    await held
    await route.continue()
  })
  await page.goto('/picks/new')
  await page.getByText('Use Claude outside the app, without API costs').click()
  const outside = page.locator('#outside-claude')
  const checking = outside.getByText('Checking how much data this needs…')
  const get = outside.getByRole('button', { name: 'Get the prompt', exact: true })
  await expect(checking).toBeVisible()
  await expect(get).toBeDisabled()
  await outside.screenshot({ path: info.outputPath('checking.png') })
  release()
  await expect(get).toBeEnabled()
  await expect(checking).toBeHidden()
})

test('a picks prompt comes with a message to send, and a warning when its week has begun', async ({
  page,
}, info) => {
  await page.route('**/api/v1/picks/prompt', (route) =>
    route.fulfill({
      json: {
        prompt: '## Instructions\n\nPick from the table.',
        filename: 'pyqxel-claudes-picks.md',
        prompt_tokens: 600_000,
        context: {
          today: '2026-12-01',
          horizon: '1 week',
          horizon_weeks: 1,
          holding_until: '2026-12-04T21:00:00Z',
        },
      },
    }),
  )
  await page.goto('/picks/new')
  await page.getByText('Use Claude outside the app, without API costs').click()
  const outside = page.locator('#outside-claude')
  const get = outside.getByRole('button', { name: 'Get the prompt', exact: true })
  await expect(get).toBeEnabled()
  await get.click()
  const message = outside.locator('.opening-message blockquote')
  await expect(message).toHaveText(
    /^I made this prompt with PyQxel, an investment research app I use\..*Read the whole file/,
  )
  await expect(outside.getByRole('button', { name: 'Copy message' })).toBeVisible()
  await expect(outside.getByText(/the 1 week it plans has already ended/)).toBeVisible()
  await expect(outside.getByText(/the message above asks it to read the whole file/)).toBeVisible()
  // The message is the person's own, never part of the prompt.
  await expect(outside.getByLabel('Prompt for Claude')).toHaveValue(
    '## Instructions\n\nPick from the table.',
  )
  // Beside the message, an "i" says how Claude searches there and why to set no low limit.
  const searches = outside.getByRole('button', { name: 'About Web searches outside the app' })
  await expect(searches).toBeVisible()
  await searches.click()
  await expect(page.getByText(/so PyQxel cannot cap or count them/)).toBeVisible()
  await page.keyboard.press('Escape')
  for (const size of [page.viewportSize()!, { width: 375, height: 812 }]) {
    await page.setViewportSize(size)
    const width = await page.evaluate(() => document.documentElement.scrollWidth)
    expect(width).toBeLessThanOrEqual(size.width)
  }
  await outside.screenshot({ path: info.outputPath('opening.png') })
})

test('a prompt kept before PyQxel noted whose it was is asked about, then found again', async ({
  page,
}) => {
  await signIn(page)
  await page.goto('/picks')
  await page.evaluate(() =>
    localStorage.setItem('pyqxel.exportedPrompt.picks.answer', JSON.stringify('An old answer')),
  )
  await page.goto('/picks/new#outside-claude')
  const outside = page.locator('#outside-claude')
  await expect(outside.getByText(/from before PyQxel noted whose/)).toBeVisible()
  await expect(outside.getByLabel('Claude’s answer')).toHaveValue('')
  await outside.getByRole('button', { name: 'Yes, keep them' }).click()
  await expect(outside.getByLabel('Claude’s answer')).toHaveValue('An old answer')
  await expect(outside.getByText(/from before PyQxel noted whose/)).toHaveCount(0)
  await outside.getByLabel('Claude’s answer').fill('')
})

test('picks offer no choice of brief article summaries, which every list now uses', async ({
  page,
}) => {
  await page.goto('/picks/new')
  await expect(page.getByRole('heading', { name: 'Research and Your Context' })).toBeVisible()
  await expect(page.getByRole('checkbox', { name: 'Brief article summaries' })).toHaveCount(0)
})

test('tickers can be added to Claude’s Picks, and every candidate searched', async ({
  page,
}, info) => {
  // The added tickers follow the account, which the phone run shares.
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  await signIn(page)
  await page.goto('/picks/new')
  const form = page.locator('#picks-candidates')
  await form.getByText(/^See every ticker Claude would weigh/).click()
  await expect(form.getByRole('link', { name: 'ALFA', exact: true })).toBeVisible()
  await form.getByRole('searchbox', { name: 'Search the list' }).fill('bravo')
  await expect(form.getByRole('link', { name: 'BRAVO', exact: true })).toBeVisible()
  await expect(form.getByRole('link', { name: 'ALFA', exact: true })).toHaveCount(0)

  const add = form.getByRole('combobox', { name: 'Add a ticker for Claude to weigh' })
  await add.fill('ALFB')
  await page.getByRole('option', { name: /ALFB/ }).first().click()
  await expect(form.getByRole('button', { name: 'Remove ALFB' })).toBeVisible()
  await form.getByRole('searchbox', { name: 'Search the list' }).fill('ALFB')
  await expect(form.locator('.picks-candidate-list')).toContainText('Added by you')

  // Left as the other tests expect it: the list follows the account.
  await form.getByRole('button', { name: 'Remove ALFB' }).click()
  await expect(form.getByRole('button', { name: 'Remove ALFB' })).toHaveCount(0)
})

test('the whole screener is weighed in two passes, outside the app too', async ({ page }, info) => {
  // The choice follows the account, which the phone run shares.
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  // The seeded screener is small enough for the leaders to cover, so a large one is served.
  await page.route('**/api/v1/picks/first-pass/estimate', (route) =>
    route.fulfill({
      json: {
        securities: 6200,
        eligible: 3900,
        parts: 2,
        shortlist: 300,
        first_pass_model: 'claude-sonnet-5-5',
        first_pass_tokens: 290000,
        first_pass_cost: 0.81,
        first_pass_seconds: 120,
        main_pass_model: 'claude-opus-5-5',
        main_pass_added_candidates: 300,
        main_pass_added_tokens: 60000,
        main_pass_added_cost: 0.24,
        needed: true,
      },
    }),
  )
  const part = (number: number) => ({
    number,
    of: 2,
    securities: 1950,
    sectors: number === 1 ? ['Energy', 'Finance'] : ['Technology', 'ETFs'],
    quota: 150,
    prompt: `Part ${number}'s prompt`,
    filename: `pyqxel-first-pass-part-${number}-of-2-prompt.md`,
  })
  await page.route('**/api/v1/picks/first-pass/prompt', (route) =>
    route.fulfill({ json: { parts: [part(1), part(2)], eligible: 3900, needed: true } }),
  )
  let imported: unknown = null
  await page.route('**/api/v1/picks/first-pass/import', (route) => {
    imported = route.request().postDataJSON()
    return route.fulfill({
      json: {
        shortlist: [{ symbol: 'BRAVO', reason: 'Cheap for its growth.', wildcard: false }],
        weighed: 3900,
        parts: 2,
        model: 'claude-sonnet-5-5',
        effort: 'medium',
        outside: true,
        made_at: '2026-12-03T15:00:00Z',
        dropped: [],
      },
    })
  })

  await page.goto('/picks/new')
  const form = page.locator('#picks-candidates')
  const whole = form.getByRole('checkbox', { name: 'Weigh the whole screener' })
  await whole.check()
  await expect(form.getByText(/reads 3,900 of the screener’s 6,200 securities/)).toBeVisible()
  await expect(form.getByRole('button', { name: '300 securities' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )

  await page.getByText('Use Claude outside the app, without API costs').click()
  await expect(page.getByText(/Step 1 of 2: the first pass over the whole screener/)).toBeVisible()
  // The main prompt holds the first pass's shortlist, so it waits for step 1.
  await expect(page.getByText(/Step 2 of 2: the main pass/)).toBeVisible()
  await expect(page.getByText(/Finish step 1 first/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Get the prompt' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Get the first-pass prompts' }).click()
  await expect(page.getByRole('button', { name: 'Copy part 2' })).toBeVisible()
  // Each part has its own message to send with it, saying it only shortlists, never in the
  // file itself; Sonnet at High effort is suggested.
  const step1 = page.locator('.first-pass-outside')
  await expect(step1.getByText(/Sonnet at High effort is enough here/)).toBeVisible()
  await expect(step1.getByText('Send this message with part 2:')).toBeVisible()
  await expect(
    step1.getByText(
      /It is part 2 of 2 of the first pass, the first of two steps: it only shortlists/,
    ),
  ).toBeVisible()
  await expect(step1.getByRole('button', { name: 'Copy message 1' })).toBeVisible()
  await step1.screenshot({ path: info.outputPath('first-pass-messages.png') })
  await page.setViewportSize({ width: 375, height: 800 })
  await step1.screenshot({ path: info.outputPath('first-pass-messages-phone.png') })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
  await page.setViewportSize({ width: 1280, height: 800 })
  const use = page.getByRole('button', { name: 'Use these answers' })
  await expect(use).toBeDisabled()
  await page.getByLabel('Claude’s answer to part 1').fill('{"shortlist": []}')
  await page.getByLabel('Claude’s answer to part 2').fill('{"shortlist": []}')
  await use.click()
  await expect(page.getByText(/The first pass is ready: 1 security shortlisted/)).toBeVisible()
  expect(imported).toMatchObject({ request: { whole_screener: true, shortlist_size: 300 } })
  await expect(page.getByText(/Finish step 1 first/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Get the prompt' })).toBeEnabled()

  // Editing the notes keeps the first pass, and says the main prompt takes the new ones.
  const notes = page.locator('#picks-form').getByLabel('Anything else')
  const before = await notes.inputValue()
  await notes.fill(`${before} prefer dividends`)
  await expect(page.getByText(/Your notes changed after this first pass/)).toBeVisible()
  await expect(page.getByText(/Finish step 1 first/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Get the prompt' })).toBeEnabled()
  await notes.fill(before)
  await expect(page.getByText(/Your notes changed after this first pass/)).toHaveCount(0)

  // Left as the other tests expect it: the choice follows the account.
  await whole.uncheck()
})

test('the screener links to its refresh schedule, a tab of its own', async ({ page }) => {
  await page.goto('/screener')
  await page.getByRole('link', { name: 'Refresh Schedule' }).first().click()

  await expect(page).toHaveURL(/\/screener\/refresh/)
  await expect(page.getByRole('heading', { level: 1, name: 'Refresh Schedule' })).toBeVisible()
  await expect(page.locator('#nightly-refresh')).toBeVisible()
})

test('a screener with no universe shows its notice, not an empty table and pager', async ({
  page,
}) => {
  await page.route('**/api/v1/screener/status', (route) =>
    route.fulfill({ json: { stocks: 0, own: false, sectors: [] } }),
  )
  await page.goto('/screener')
  await expect(page.locator('main .notice').first()).toBeVisible()
  await expect(page.locator('#screen')).toBeVisible()
  await expect(page.locator('#matches')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Next' })).toHaveCount(0)
})

test('the portfolio review keeps every review in its saved ones', async ({ page }) => {
  await signIn(page)
  await page.goto('/portfolio')
  await openPortfolio(page, 1)
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const review = page.locator('#ai-review')
  await review.getByText(/^Saved reviews/).click()
  await expect(review.getByText('No reviews yet.')).toBeVisible()
})

test('picks can be scheduled, weekly on Sunday and monthly on the last day by default', async ({
  page,
}) => {
  await signIn(page)
  await page.goto('/picks/new')
  const schedule = page.locator('#picks-schedule')
  await expect(schedule.getByRole('heading', { name: 'Make Picks on a Schedule' })).toBeVisible()
  await schedule.getByRole('checkbox', { name: 'Every week, to hold for a week' }).check()
  await expect(schedule.getByRole('combobox').first()).toHaveValue('6')
  await schedule.getByRole('checkbox', { name: 'Every month, to hold for a month' }).check()
  await expect(schedule.getByRole('combobox').nth(1)).toHaveValue('-1')
  // No Anthropic key in this browser: it says so rather than store nothing.
  await expect(schedule.getByText('Add an Anthropic key in Settings first.')).toBeVisible()
  // A schedule never pays for the first pass over the whole screener, and says so.
  const firstPass = schedule.getByText(/Scheduled runs skip the first pass/)
  await expect(firstPass).toHaveCount(0)
  await page.getByRole('checkbox', { name: 'Weigh the whole screener' }).check()
  await expect(firstPass).toBeVisible()
  await expect(
    schedule.getByRole('button', { name: /No first pass on scheduled picks/ }),
  ).toBeVisible()
})

test('a weekly rebuild of a taxed portfolio, and a schedule’s fixed cash, are warned of', async ({
  page,
}, info) => {
  await signIn(page)
  // A saved weekly schedule that rebuilds Portfolio 1 with the $1,000 of cash entered then.
  await page.route('**/api/v1/me/picks-schedule', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const body = await response.json()
    await route.fulfill({
      response,
      json: {
        ...body,
        enabled: true,
        weekly: { weekday: 6, time: '09:00' },
        request: {
          profile: { horizon: { years: 0, months: 0, weeks: 1 }, recurring: true },
          holdings_portfolios: [1],
          rebuild: true,
          cash_available: 1000,
        },
      },
    })
  })
  await page.goto('/picks/new')
  const schedule = page.locator('#picks-schedule')
  await expect(
    schedule.getByText(
      'Each scheduled rebuild assumes the same $1,000 of cash you entered when you saved the schedule.',
      { exact: false },
    ),
  ).toBeVisible()
  await schedule.screenshot({ path: info.outputPath('schedule-fixed-cash.png') })

  const goal = page.locator('#picks-form')
  const money = page.locator('#picks-money')
  const taxNote = goal.getByText('A weekly rebuild sells often', { exact: false })
  await goal.getByRole('button', { name: '1 week' }).click()
  await goal.getByLabel('Let Claude keep picks past the holding period when that is best').check()
  await goal.getByLabel('I will make new picks each period (recurring)').check()
  await money.getByRole('button', { name: 'Portfolio 1' }).click()
  await expect(taxNote).toBeHidden()
  await money.getByRole('checkbox', { name: /Rebuild this portfolio into the picks/ }).check()
  await expect(taxNote).toBeVisible()
  await taxNote.scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('weekly-rebuild-taxes.png') })
  // Not for an untaxed account, nor for a longer period.
  const untaxed = money.getByRole('checkbox', { name: 'Portfolio 1 (Account type not set)' })
  await untaxed.check()
  await expect(taxNote).toBeHidden()
  await untaxed.uncheck()
  await expect(taxNote).toBeVisible()
  await goal.getByRole('button', { name: '1 month' }).click()
  await expect(taxNote).toBeHidden()

  // Left as the other tests expect it.
  await money.getByRole('checkbox', { name: /Rebuild this portfolio into the picks/ }).uncheck()
  await money.getByRole('button', { name: 'Portfolio 1' }).click()
  await goal.getByLabel('I will make new picks each period (recurring)').uncheck()
  await goal.getByLabel('Let Claude keep picks past the holding period when that is best').uncheck()
  await goal.getByRole('button', { name: '1 year' }).click()
})

test('the portfolio links to Claude’s Picks, which the review can weigh', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'The picks are checked at desktop width.')
  await signIn(page)
  await page.goto('/portfolio')
  await openPortfolio(page, 1)
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  await page.locator('#ai-review').getByText('Tailor the plan to your goals (optional)').click()
  await expect(
    page.locator('#ai-review').getByRole('checkbox', {
      name: 'Let the review see my latest Claude’s Picks',
    }),
  ).toBeVisible()
  await page.locator('#claudes-picks').getByRole('link', { name: 'Open Claude’s Picks' }).click()

  await expect(page).toHaveURL(/\/picks$/)
  await expect(page.getByText('Cheap growth, with a bond fund to steady it.')).toBeVisible()
})

test('the Markets page explains the trading sessions beside its status', async ({ page }) => {
  await signIn(page)
  // With no Finnhub key the server knows no status, so give the page one in the overnight
  // session that began on December 6, 2026.
  await page.route('**/api/v1/markets/calendar**', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    await route.fulfill({
      response,
      json: {
        ...body,
        status: {
          is_open: true,
          session: 'overnight',
          holiday: null,
          as_of: '2026-12-07T03:00:00Z',
          next_open: '2026-12-07T14:30:00Z',
        },
      },
    })
  })
  await page.goto('/markets')

  await expect(
    page.getByText(/^US markets open, overnight session, regular hours open .* at 9:30 AM ET$/),
  ).toBeVisible()
  await page.getByRole('button', { name: 'About US trading sessions' }).click()
  await expect(page.getByRole('tooltip')).toContainText('Nasdaq and NYSE Arca also trade overnight')
  await expect(page.getByRole('tooltip')).toContainText(
    'Fidelity’s extended hours take limit orders only',
  )
})

test('a rebuilt portfolio sells first, in dollars or percentages', async ({ page }, info) => {
  test.skip(info.project.name === 'phone', 'The picks are checked at desktop width.')
  await signIn(page)
  // The seeded picks, served as a rebuild of a $20,000 portfolio that sells DELTA.
  await page.route('**/api/v1/picks/latest', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    const total = 20_000
    await route.fulfill({
      response,
      json: {
        ...body,
        context: {
          ...body.context,
          rebuild: true,
          cash: 1_000,
          portfolio_value: total,
          holdings: [
            {
              symbol: 'DELTA',
              shares: 40,
              accounts: ['Portfolio 1 (40)'],
              value: 4_000,
              weight: 0.2,
              price: 100,
              money_market: false,
            },
          ],
        },
        report: {
          ...body.report,
          sells: [
            {
              symbol: 'DELTA',
              name: 'Delta Example Inc.',
              action: 'sell',
              target_weight: 0,
              reason: 'Its energy exposure doubles the risk this profile allows.',
              order_type: 'market',
              limit_price: null,
              time_in_force: 'day',
              good_for_days: null,
              cancel_after: '2026-12-03',
            },
          ],
        },
      },
    })
  })
  await page.goto('/picks')

  const picks = page.locator('#picks')
  await expect(picks.getByRole('heading', { name: 'Sell first' })).toBeVisible()
  await expect(picks.getByText(/Sell all 40 shares of DELTA \(about \$4,000\)/)).toBeVisible()
  await expect(picks.getByText('Rebuilds $20,000: your holdings and $1,000 of cash.')).toBeVisible()
  await picks.screenshot({ path: info.outputPath('rebuild-dollars.png') })
  await picks.getByRole('button', { name: 'Percentages', exact: true }).click()
  await expect(
    picks.getByText('Sell all of your DELTA with a market order', { exact: false }),
  ).toBeVisible()

  // The form offers the rebuild once a portfolio's holdings are shown.
  await openMakePicks(page)
  const form = page.locator('#picks-money')
  await form.getByRole('button', { name: 'Portfolio 1' }).click()
  await form.getByRole('checkbox', { name: /Rebuild this portfolio into the picks/ }).check()
  await expect(
    form.getByLabel('Cash to trade, besides money-market funds, in dollars'),
  ).toBeVisible()
  await expect(form.getByText('Size the picks by')).toBeHidden()
  // Each portfolio shown says whether its sales are taxed, for this list alone.
  const untaxed = form.getByRole('checkbox', { name: 'Portfolio 1 (Account type not set)' })
  await expect(untaxed).not.toBeChecked()
  await untaxed.check()
  await expect(untaxed).toBeChecked()
  // Kept with the rest of the form, so a reload does not quietly tax this list's sales.
  await page.reload()
  await expect(untaxed).toBeChecked()
  await expect(
    form.getByRole('checkbox', { name: /account whose sales aren’t taxed/ }),
  ).toHaveCount(0)
  // Sizing by risk offers to skip the small trades it alone makes; Claude's sizes do not.
  const skip = form.getByRole('checkbox', { name: 'Skip small trades that only sizing makes' })
  await form.getByRole('button', { name: 'By risk' }).click()
  await expect(skip).not.toBeChecked()
  await skip.check()
  await expect(form.getByRole('button', { name: 'About Skip small trades' })).toBeVisible()
  await form.screenshot({ path: info.outputPath('rebuild-form.png') })
  await form.getByRole('button', { name: 'As Claude weighs them' }).click()
  await expect(skip).toHaveCount(0)
  // Left as the other tests expect.
  await untaxed.uncheck()
})

/** Serves `/picks/stream` as `answer` makes it from the seeded latest picks, keeping the
 * request each time it is asked. */
async function mockPicksStream(
  page: Page,
  answer: (latest: { context: object; report: object } & Record<string, unknown>) => object,
): Promise<Record<string, unknown>[]> {
  const asked: Record<string, unknown>[] = []
  await page.route('**/api/v1/picks/stream', async (route) => {
    asked.push(route.request().postDataJSON() as Record<string, unknown>)
    const latest = await route.fetch({
      url: route
        .request()
        .url()
        .replace(/\/stream$/, '/latest'),
      method: 'GET',
    })
    const result = answer(await latest.json())
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: `event: result\ndata: ${JSON.stringify(result)}\n\n`,
    })
  })
  return asked
}

/** A pick of the seeded list placed in the accounts given, as [portfolio, weight]. */
function placed(pick: Record<string, unknown>, money: number, ...split: [number, number][]) {
  return {
    ...pick,
    weight: split.reduce((sum, [, weight]) => sum + weight, 0),
    allocations: split.map(([portfolio, weight]) => ({
      portfolio,
      weight,
      dollars: weight * money,
    })),
  }
}

/** Puts the picks' form back as the other tests expect it: no portfolio shown. */
async function showNoPortfolios(page: Page): Promise<void> {
  if (!(await page.locator('#picks-money').isVisible())) await openMakePicks(page)
  const form = page.locator('#picks-money')
  for (const name of ['Portfolio 1', 'Retirement']) {
    const button = form.getByRole('button', { name, exact: true })
    if ((await button.getAttribute('aria-pressed')) === 'true') await button.click()
  }
}

test('two portfolios are rebuilt each in its own account, one marked untaxed', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'The picks are checked at desktop width.')
  await signIn(page)
  await page.addInitScript(() =>
    localStorage.setItem('pyqxel.providerKeys', JSON.stringify({ anthropic: 'sk-ant-test' })),
  )
  const asked = await mockPicksStream(page, (latest) => {
    const [bravo, charl, bndx] = (latest.report as { picks: Record<string, unknown>[] }).picks
    const sell = {
      name: 'x',
      reason: 'Claude’s reason.',
      order_type: 'market',
      limit_price: null,
      time_in_force: 'day',
      good_for_days: null,
      cancel_after: '2026-12-08',
    }
    return {
      ...latest,
      id: null,
      context: {
        ...latest.context,
        rebuild: true,
        cash: 1_000,
        portfolio_value: 10_000,
        per_account: true,
        untaxed_portfolios: [2],
        accounts: [
          {
            portfolio: 1,
            name: 'Portfolio 1',
            account_type: null,
            sales_taxed: null,
            cash: 1_000,
            value: 6_000,
            holdings: [{ symbol: 'ALFA', shares: 50, value: 5_000, money_market: false }],
          },
          {
            portfolio: 2,
            name: 'Retirement',
            account_type: null,
            sales_taxed: false,
            cash: 0,
            value: 4_000,
            holdings: [{ symbol: 'CHARL', shares: 40, value: 4_000, money_market: false }],
          },
        ],
      },
      report: {
        ...latest.report,
        picks: [
          placed(bravo, 10_000, [1, 0.5]),
          // Claude meant to keep all of it; sizing trims it, so the card must say so.
          {
            ...placed(charl, 10_000, [2, 0.3]),
            claude_weight: 0.4,
            allocations: [{ portfolio: 2, weight: 0.3, dollars: 3_000, claude_weight: 0.4 }],
          },
          placed(bndx, 10_000, [1, 0.1], [2, 0.1]),
        ],
        sells: [
          { ...sell, symbol: 'ALFA', action: 'sell', target_weight: 0, portfolio: 1 },
          { ...sell, symbol: 'CHARL', action: 'trim', target_weight: 0.3, portfolio: 2 },
        ],
      },
    }
  })
  await page.goto('/picks/new')

  const form = page.locator('#picks-money')
  await form.getByRole('button', { name: 'Portfolio 1', exact: true }).click()
  await form.getByRole('button', { name: 'Retirement', exact: true }).click()
  await form.getByRole('checkbox', { name: /Rebuild these portfolios into the picks/ }).check()
  await form.getByRole('checkbox', { name: 'Retirement (Account type not set)' }).check()
  await expect(
    form.getByLabel('Cash to trade, besides money-market funds, in dollars'),
  ).toHaveCount(0)
  await form
    .getByLabel('Cash to trade in Portfolio 1, besides money-market funds, in dollars')
    .fill('1000')
  await page.getByRole('button', { name: 'Get Claude’s Picks' }).click()

  const picks = page.locator('#picks')
  const taxable = picks.getByRole('region', { name: 'Orders in Portfolio 1' })
  const retirement = picks.getByRole('region', { name: 'Orders in Retirement' })
  await expect(taxable).toBeVisible()
  expect(asked[0]).toMatchObject({
    rebuild: true,
    untaxed_portfolios: [2],
    cash_by_portfolio: { '1': 1000, '2': 0 },
    cash_available: 0,
  })
  // Each account sells first, then buys, from its own money.
  await expect(taxable).toContainText('Rebuilds $6,000: its holdings and $1,000 of cash.')
  await expect(taxable).toContainText('Sell all 50 shares of ALFA (about $5,000)')
  await expect(taxable).toContainText('Buy BRAVO in Portfolio 1')
  await expect(taxable).not.toContainText('CHARL')
  await expect(retirement).toContainText('Trim CHARL')
  await expect(retirement).toContainText('Sell 10 shares of CHARL (about $1,000)')
  await expect(retirement).toContainText('Buy BNDX in Retirement')
  // A holding only trimmed is kept, not bought, here and on its card.
  await expect(retirement).toContainText('Keep CHARL in Retirement')
  await expect(retirement).toContainText('Keep about $3,000 in CHARL.')
  await expect(picks.getByText('What to do', { exact: true })).toHaveCount(1)
  await expect(
    picks.getByText('Portfolio 1: about $1,000 · Retirement: about $1,000'),
  ).toBeVisible()
  // Its card says the sizing changed Claude's plan, with the real order.
  const changed = picks.getByText(/Claude planned to keep about what you hold/)
  await expect(changed).toContainText('sell about $1,000 in Retirement')
  await picks.screenshot({ path: info.outputPath('rebuild-by-account.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await changed.scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('sizing-note-phone.png') })
  await page.setViewportSize({ width: 1280, height: 720 })
  // Percentages are of each account's own money.
  await picks.getByRole('button', { name: 'Percentages', exact: true }).click()
  await expect(retirement).toContainText('CHARL down to 75.0% of the account, from 100.0%')

  await page.getByRole('button', { name: 'Dollars', exact: true }).click()
  await openMakePicks(page)
  await form.getByRole('checkbox', { name: /Rebuild these portfolios/ }).uncheck()
  await showNoPortfolios(page)
})

test('new money is split between two portfolios, each buy in its account', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'The picks are checked at desktop width.')
  await signIn(page)
  await page.addInitScript(() =>
    localStorage.setItem('pyqxel.providerKeys', JSON.stringify({ anthropic: 'sk-ant-test' })),
  )
  const asked = await mockPicksStream(page, (latest) => {
    const [bravo, charl, bndx] = (latest.report as { picks: Record<string, unknown>[] }).picks
    const context = latest.context as { profile: object }
    return {
      ...latest,
      id: null,
      context: {
        ...context,
        profile: { ...context.profile, amount: 10_000 },
        per_account: true,
        accounts: [
          { portfolio: 1, name: 'Portfolio 1', new_money: 3_000, holdings: [] },
          { portfolio: 2, name: 'Retirement', new_money: 7_000, holdings: [] },
        ],
      },
      report: {
        ...latest.report,
        picks: [
          placed(bravo, 10_000, [1, 0.3]),
          placed(charl, 10_000, [2, 0.5]),
          placed(bndx, 10_000, [2, 0.2]),
        ],
      },
    }
  })
  await page.goto('/picks/new')

  const form = page.locator('#picks-money')
  await form.getByRole('button', { name: 'Portfolio 1', exact: true }).click()
  await form.getByRole('button', { name: 'Retirement', exact: true }).click()
  await form.getByRole('button', { name: 'An amount', exact: true }).click()
  await form.getByRole('button', { name: 'Each account', exact: true }).click()
  await expect(form.getByLabel('Amount to invest, in dollars')).toHaveCount(0)
  await form.getByLabel('New money for Portfolio 1, in dollars').fill('3000')
  await form.getByLabel('New money for Retirement, in dollars').fill('7000')
  await page.getByRole('button', { name: 'Get Claude’s Picks' }).click()

  const picks = page.locator('#picks')
  await expect(picks.getByRole('region', { name: 'Orders in Retirement' })).toBeVisible()
  expect(asked[0]).toMatchObject({
    profile: { amount: 10_000 },
    amount_by_portfolio: { '1': 3000, '2': 7000 },
  })
  expect(asked[0]).not.toHaveProperty('cash_by_portfolio')
  const taxable = picks.getByRole('region', { name: 'Orders in Portfolio 1' })
  await expect(taxable).toContainText('$3,000 of new money.')
  await expect(taxable).toContainText('Buy BRAVO in Portfolio 1')
  const retirement = picks.getByRole('region', { name: 'Orders in Retirement' })
  await expect(retirement).toContainText('Buy CHARL in Retirement')
  await expect(retirement).toContainText('Buy BNDX in Retirement')
  // Each pick's card says where it is bought.
  await expect(picks.getByText('Portfolio 1: about $3,000', { exact: true })).toBeVisible()
  await expect(picks.getByText('Retirement: about $5,000', { exact: true })).toBeVisible()

  // One combined amount instead keeps a single list, as before.
  await openMakePicks(page)
  await form.getByRole('button', { name: 'One combined amount', exact: true }).click()
  await expect(form.getByLabel('Amount to invest, in dollars')).toBeVisible()
  await expect(form.getByLabel('New money for Retirement, in dollars')).toHaveCount(0)
  await form.getByRole('button', { name: 'Each account', exact: true }).click()
  await showNoPortfolios(page)
})

test('a recurring list’s handoff ends with PyQxel’s scorecard of the routine', async ({
  page,
}, info) => {
  await signIn(page)
  await page.route('**/api/v1/picks/latest', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    const profile = { ...body.context.profile, recurring: true }
    await route.fulfill({
      response,
      json: {
        ...body,
        context: { ...body.context, profile },
        report: { ...body.report, handoff: 'Keep BRAVO while it holds $45.' },
      },
    })
  })
  await page.route('**/api/v1/picks/*/scorecard', (route) =>
    route.fulfill({
      json: {
        lists: 3,
        excess: 0.004,
        noise: 0.012,
        turnover: 0.15,
        ranged_picks: 0,
        follow_lists: 0,
      },
    }),
  )
  await page.goto('/picks')
  const picks = page.locator('#picks')
  await picks.getByRole('tab', { name: 'For your next picks' }).click()
  await expect(
    picks.getByText(/PyQxel’s scorecard of this routine’s last 3 lists whose periods are over/),
  ).toBeVisible()
  await expect(
    picks.getByText(/Against the S&P 500: \+0\.4 points a list on average/),
  ).toBeVisible()
  await expect(picks.getByText(/Single weeks are noise/)).toBeVisible()
  await picks.getByText(/PyQxel’s scorecard/).scrollIntoViewIfNeeded()
  await page.screenshot({ path: `test-results/handoff-scorecard-${info.project.name}.png` })
})

test('a handoff is added to the next picks’ context as a labeled block, and taken out', async ({
  page,
}, info) => {
  test.skip(
    info.project.name === 'phone',
    'The context follows the account, which the phone shares.',
  )
  await signIn(page)
  const note = 'Keep BRAVO while it holds $45.'
  await page.route('**/api/v1/picks/latest', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    await route.fulfill({ response, json: { ...body, report: { ...body.report, handoff: note } } })
  })
  await page.goto('/picks/new')
  const context = page.getByLabel('Additional context (optional)')
  await context.fill('A research note on CHARL.')

  await page.getByRole('link', { name: 'Your Picks' }).click()
  const picks = page.locator('#picks')
  await picks.getByRole('tab', { name: 'For your next picks' }).click()
  const use = picks.getByRole('button', { name: 'Use in my next picks' })
  await use.click()
  const added = picks.getByRole('button', { name: 'Added to the next picks' })
  await expect(added).toHaveAttribute('aria-pressed', 'true')
  // The seeded checks go with the note, each headed by when it was made (the seed's
  // moment, so its time is matched by pattern) and the day whose prices it read.
  const made = 'made [A-Z][a-z]{2} \\d{1,2}, \\d{4}, \\d{1,2}:\\d{2} [AP]M ET'
  const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const checks = [
    'What checks on this list found, oldest first:',
    '',
    `Claude check ${made}, on prices through Nov 11, 2026:`,
    escaped("In short: Most of the list holds up; BRAVO's case has weakened."),
    'Main developments:',
    escaped('- BRAVO cut its guidance.'),
    escaped('- CHARL won a hospital contract.'),
    'What to watch:',
    escaped("- BRAVO's reset guidance"),
    escaped("- what CHARL's 8-K says"),
    escaped('- ALFA: keep. Its results beat estimates.'),
    escaped(
      '- BRAVO: trim to 10% at the next open. Its guidance was cut, though the thesis holds.',
    ),
    escaped(
      '- Add to CHARL, 5% of the money. Its contract news supports it, and $30 leaves room to its target.',
    ),
    escaped('Its note for the next list, as the person’s last check before it:'),
    escaped('Keep ALFA past the period while it holds $40.'),
    escaped('Do not buy BRAVO back before its guidance is reset.'),
    '',
    `Automatic check ${made}, on prices through Nov 12, 2026:`,
    escaped(
      '- CHARL: Filed an 8-K with the SEC on Thu, Nov 12 (a serious filing, of a kind that often comes before large losses)',
    ),
    escaped('- BRAVO: Reached its stop-loss on Thu, Nov 12'),
    escaped('- CHARL: Charl wins a hospital contract'),
  ].join('\n')
  const block = new RegExp(
    `^${escaped(`A research note on CHARL.\n\nFrom Claude’s Picks of Nov 10, 2026: its handoff for this list\n${note}\n\n`)}${checks}\n${escaped('[End of the handoff from Claude’s Picks]')}$`,
  )
  await openMakePicks(page)
  await expect(context).toHaveValue(block)

  // It stays on after a reload, since it reads the stored context.
  await page.goto('/picks')
  await picks.getByRole('tab', { name: 'For your next picks' }).click()
  await expect(added).toBeVisible()
  await added.click()
  await expect(use).toHaveAttribute('aria-pressed', 'false')
  await openMakePicks(page)
  await expect(context).toHaveValue('A research note on CHARL.')

  // Cleared by hand, the button is off too.
  await page.getByRole('button', { name: 'Clear' }).click()
  await page.getByRole('link', { name: 'Your Picks' }).click()
  await picks.getByRole('tab', { name: 'For your next picks' }).click()
  await expect(use).toBeVisible()
})

test('a review can be offered screener candidates, narrowed, with the wait in view', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  await signIn(page)
  await page.goto('/portfolio')
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const review = page.locator('#ai-review')
  // How long gathering takes is in view without opening the options.
  await expect(review.getByRole('combobox', { name: 'Wait for more data' })).toBeVisible()
  await expect(review.getByText(/^In all, about /)).toContainText('for Claude to write')

  const offer = review.getByRole('checkbox', { name: 'Suggest buys from the screener' })
  await offer.check()
  await review
    .getByRole('group', { name: 'Kinds of candidate' })
    .getByRole('button', { name: 'Stocks', exact: true })
    .click()
  await review
    .getByRole('group', { name: 'How many candidates' })
    .getByRole('button', { name: '10', exact: true })
    .click()
  await expect(review.getByRole('group', { name: 'Company size' })).toBeVisible()
  await expect(review.getByRole('group', { name: 'Sectors' })).toBeVisible()

  // The wait's "i" now counts the candidates among what each wait gathers.
  await review.getByRole('button', { name: 'About Time to gather data' }).click()
  await expect(page.getByRole('tooltip')).toContainText('Screener candidates: news for')
  await page.keyboard.press('Escape')
  await review.screenshot({ path: info.outputPath('review-candidates.png') })

  // Left off, as the other tests expect.
  await offer.uncheck()
})

test('a review can weigh the whole screener for its candidates, in two steps outside', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  // The seeded screener is small, so a large one's answers are stood in for.
  let estimated: unknown = null
  await page.route('**/api/v1/portfolio/analysis/first-pass/estimate', (route) => {
    estimated = route.request().postDataJSON()
    return route.fulfill({
      json: {
        securities: 6200,
        eligible: 2400,
        parts: 2,
        shortlist: 150,
        first_pass_model: 'claude-sonnet-5-5',
        first_pass_tokens: 180000,
        first_pass_cost: 0.5,
        first_pass_seconds: 90,
        main_pass_model: 'claude-opus-5-5',
        main_pass_added_candidates: 150,
        main_pass_added_tokens: 30000,
        main_pass_added_cost: 0.12,
        needed: true,
      },
    })
  })
  await signIn(page)
  await page.goto('/portfolio')
  await openPortfolio(page, 1)
  await page
    .getByRole('navigation', { name: 'Portfolio pages' })
    .getByRole('link', { name: 'AI Review' })
    .click()
  const review = page.locator('#ai-review')
  const offer = review.getByRole('checkbox', { name: 'Suggest buys from the screener' })
  await offer.check()
  const whole = review.getByRole('checkbox', { name: 'Weigh the whole screener' })
  await whole.check()
  await review.getByRole('button', { name: '150 securities' }).click()
  await expect(review.getByText(/reads 2,400 of the screener’s 6,200 securities/)).toBeVisible()
  expect(estimated).toMatchObject({ candidates: { whole_screener: true, shortlist_size: 150 } })

  // Outside the app the first pass is step 1. (The seeded holdings have no prices, so
  // the review itself, and so its prompts, cannot be made here.)
  await review.locator('.external-claude summary').click()
  await expect(
    review.getByText(/Step 1 of 2: the first pass over the whole screener/),
  ).toBeVisible()
  await expect(review.getByText(/Step 2 of 2: the main pass/)).toBeVisible()
  await expect(review.getByText(/Finish step 1 first/)).toBeVisible()

  // Left off, as the other tests expect.
  await review.getByRole('button', { name: '300 securities' }).click()
  await whole.uncheck()
  await offer.uncheck()
})

test('the refresh lists every ticker it covers, and Claude’s Picks adds one in a click', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  // The seeded account has no refresh of its own, so its answers are stood in for.
  const refreshed = '2026-11-10T06:00:00Z'
  await page.route('**/api/v1/me/nightly-refresh/tickers', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        in_screener: 1,
        refreshed_at: refreshed,
        notes: [],
        tickers: [
          {
            symbol: 'ALFA',
            name: 'Alfa Example Inc.',
            kind: 'stock',
            sets: ['nasdaq'],
            status: 'in_screener',
            refreshed_at: refreshed,
          },
          {
            symbol: 'TINY',
            name: 'Tiny Corp',
            kind: 'stock',
            sets: ['nasdaq'],
            status: 'left_out',
            refreshed_at: null,
          },
        ],
      },
    }),
  )
  await signIn(page)
  await page.goto('/screener/refresh')
  const list = page.locator('#refresh-tickers')
  await list.getByText(/^See every ticker the screener would refresh/).click()
  await expect(list).toContainText('1 of them are in your screener now')
  await expect(list.getByRole('link', { name: 'ALFA', exact: true })).toBeVisible()
  await expect(list).toContainText('from the refresh of Nov 10')
  await expect(list.getByRole('cell', { name: 'In screener' })).toBeVisible()
  await list.getByLabel('Show').selectOption('missing')
  await expect(list.getByRole('link', { name: 'ALFA', exact: true })).toHaveCount(0)
  await expect(list).toContainText('Not held: too small or no figures')

  let added: string[] = []
  await page.route('**/api/v1/picks/candidates', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    await route.fulfill({ json: { ...body, own: true, missing: ['ZZZ'] } })
  })
  await page.route('**/api/v1/me/nightly-refresh/coverage', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        tickers: [
          {
            symbol: 'ZZZ',
            status: added.includes('ZZZ') ? 'next_refresh' : 'not_covered',
            refreshed_at: null,
            can_add: !added.includes('ZZZ'),
          },
        ],
      },
    }),
  )
  await page.route('**/api/v1/me/nightly-refresh/custom-symbols', async (route) => {
    added = (route.request().postDataJSON() as { symbols: string[] }).symbols
    await route.fulfill({ json: { enabled: true, custom_symbols: added } })
  })
  await page.goto('/picks/new')
  const form = page.locator('#picks-candidates')
  const add = form.getByRole('combobox', { name: 'Add a ticker for Claude to weigh' })
  await add.fill('ZZZ')
  await add.press('Enter')
  await expect(form).toContainText('Your nightly refresh does not fetch ZZZ')
  await form.getByRole('button', { name: 'Add ZZZ to my refresh' }).click()
  await expect(form).toContainText('Your next nightly refresh brings in ZZZ')
  expect(added).toEqual(['ZZZ'])
  await form.getByRole('button', { name: 'Remove ZZZ' }).click()
})

/** The authenticator code for a base32 `secret` at `moment`, as an authenticator app
 * computes it (RFC 6238, HMAC-SHA1, six digits). */
async function totpCode(secret: string, moment: number = Date.now()): Promise<string> {
  const { createHmac } = await import('node:crypto')
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  let bits = ''
  for (const letter of secret.replace(/\s/g, '').toUpperCase()) {
    bits += alphabet.indexOf(letter).toString(2).padStart(5, '0')
  }
  const key = Buffer.from(bits.match(/.{8}/g)!.map((byte) => parseInt(byte, 2)))
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(moment / 30_000)))
  const digest = createHmac('sha1', key).update(counter).digest()
  const offset = digest[digest.length - 1] & 0x0f
  return String((digest.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, '0')
}

test('two-factor sign-in turns on with a scanned code and off with a recovery code', async ({
  page,
}, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  await page.goto('/settings#two-factor')
  const card = page.locator('#two-factor')
  await card.getByRole('button', { name: 'Turn on two-factor sign-in' }).click()
  await expect(card.getByRole('img', { name: /QR code/ })).toBeVisible()
  await card.getByText('Cannot scan it? Type this key instead').click()
  const secret = (await card.locator('.two-factor-secret').textContent()) ?? ''
  await card.getByLabel(/six-digit code/).fill(await totpCode(secret))
  // The seeded account's key is the one these tests use, so no device is signed out.
  await card.getByLabel(/Sign out every other browser/).uncheck()
  await card.getByRole('button', { name: 'Turn on', exact: true }).click()

  // The codes stay blurred, out of the accessibility tree, until revealed.
  const codes = card.getByRole('list', { name: 'Recovery codes' }).locator('code')
  await expect(codes).toHaveCount(0)
  await card.getByRole('button', { name: 'Reveal codes' }).click()
  await expect(codes).toHaveCount(10)
  const recovery = (await codes.first().textContent()) ?? ''
  await card.getByRole('button', { name: 'I saved them' }).click()
  await expect(card.getByText('10 recovery codes left.')).toBeVisible()

  await card.getByRole('button', { name: 'Turn off' }).click()
  await card.getByLabel(/to turn two-factor sign-in off/).fill(recovery)
  await card.getByRole('button', { name: 'Turn off' }).click()
  await expect(card.getByRole('button', { name: 'Turn on two-factor sign-in' })).toBeVisible()
})

test('canceling a recovery by email from Settings asks for a code', async ({ page }, info) => {
  test.skip(info.project.name === 'phone', 'Account choices are checked at desktop width.')
  const status = {
    available: true,
    enabled: true,
    enabled_at: '2026-12-01T12:00:00Z',
    recovery_codes_left: 10,
    recovery_ready_at: '2026-12-05T12:00:00Z',
  }
  await page.route('**/api/v1/me/two-factor', (route) => route.fulfill({ json: status }))
  let sent: unknown = null
  await page.route('**/api/v1/me/two-factor/recovery/cancel', (route) => {
    sent = route.request().postDataJSON()
    return route.fulfill({ json: { ...status, recovery_ready_at: null } })
  })
  await page.goto('/settings#two-factor')
  const card = page.locator('#two-factor')
  await card.getByRole('button', { name: 'Cancel it' }).click()
  await card.getByLabel(/to cancel turning two-factor sign-in off/).fill('123456')
  await card.getByRole('button', { name: 'Cancel turning it off' }).click()
  await expect.poll(() => sent).toEqual({ code: '123456' })
})

test('a run’s performance can include its checks, and a check can be deleted', async ({ page }) => {
  const asked: string[] = []
  // The test server has no price keys, so the list comes back priced here.
  await page.route('**/api/v1/picks/*/performance?*', (route) => {
    const on = new URL(route.request().url()).searchParams.get('include_checks') === 'true'
    asked.push(on ? 'on' : 'off')
    const bravo = {
      symbol: 'BRAVO',
      weight: 0.5,
      start_price: 50,
      latest_price: on ? 46 : 44,
      gain: on ? -0.08 : -0.12,
      contribution: on ? -0.04 : -0.06,
      status: on ? 'check_sold' : 'held',
      note: on ? 'Sold at the Nov 12 open, $46.00, on a check’s advice.' : null,
    }
    const charl = {
      symbol: 'CHARL',
      weight: 0.05,
      start_price: 30,
      latest_price: 31.5,
      gain: 0.05,
      contribution: 0.0025,
      status: 'held',
      source: 'check_buy',
      bought_after: '2026-11-11',
    }
    return route.fulfill({
      json: {
        id: '00000000-0000-0000-0000-000000000001',
        benchmark: 'SPY',
        benchmark_name: 'S&P 500 (SPY)',
        start: '2026-11-10',
        as_of: '2026-11-13',
        ends_on: '2027-05-12',
        ended: false,
        total_return: on ? -0.0375 : -0.06,
        benchmark_return: 0.01,
        excess_return: on ? -0.0475 : -0.07,
        picks: on ? [bravo, charl] : [bravo],
        series: [
          { date: '2026-11-10', picks: 0, benchmark: 0 },
          { date: '2026-11-12', picks: on ? -0.04 : -0.05, benchmark: 0.005 },
          { date: '2026-11-13', picks: on ? -0.0375 : -0.06, benchmark: 0.01 },
        ],
        notice: on ? 'Adjusted by 1 Claude check: each sale at the open after its check.' : null,
        stats: null,
        include_checks: on,
        check_marks: on
          ? [
              { date: '2026-11-12', symbol: 'BRAVO', action: 'sell', price: 46 },
              { date: '2026-11-12', symbol: 'CHARL', action: 'add', price: 30 },
            ]
          : [],
      },
    })
  })
  await page.goto('/picks')
  await page.getByRole('tab', { name: 'Performance' }).click()

  // Off by default: the plan alone, with no check rows.
  const card = page.locator('#picks-performance')
  const box = card.getByRole('checkbox', { name: 'Include checks' })
  await expect(box).not.toBeChecked()
  await expect(card.getByText('Check buy of', { exact: false })).toHaveCount(0)
  await box.check()
  await expect(card.getByText('Sold on a check')).toBeVisible()
  await expect(card.getByText(/Check buy of Nov 11/)).toBeVisible()
  await expect(card.getByText(/Adjusted by 1 Claude check/)).toBeVisible()
  expect(asked).toContain('on')
  // The track record and saved lists have the same choice, apart.
  await expect(
    page.locator('#saved-picks').getByRole('checkbox', { name: 'Include checks' }),
  ).not.toBeChecked()

  // Deleting the Claude check names what goes with it; the server is not changed here.
  let deleted = ''
  await page.route('**/api/v1/picks/*/checks/*', async (route) => {
    if (route.request().method() !== 'DELETE') return route.fallback()
    deleted = route.request().url()
    const response = await route.fetch({ method: 'GET', url: deleted.replace(/\/[^/]+$/, '') })
    const body = await response.json()
    body.checks = body.checks.filter((check: { kind: string }) => check.kind !== 'claude')
    return route.fulfill({ json: body })
  })
  await page.getByRole('tab', { name: /Saved Checks/ }).click()
  const panel = page.getByRole('tabpanel', { name: /Saved Checks/ })
  await panel.getByRole('button', { name: /Delete the check of Nov 11/ }).click()
  const dialog = page.getByRole('alertdialog', { name: /Delete the Claude check of Nov 11/ })
  await expect(dialog.getByText('No later checks are affected.')).toBeVisible()
  await expect(dialog.getByText(/Automatic checks are kept/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Delete it' }).click()
  await expect(dialog).toBeHidden()
  expect(deleted).toMatch(/\/checks\/[0-9a-f-]{36}$/)
  await expect(panel.getByText('Claude check', { exact: true })).toHaveCount(0)
  await expect(panel.getByText(/Automatic/).first()).toBeVisible()
})

test('a rebuild can keep its portfolio in step, and the portfolio says so', async ({
  page,
}, info) => {
  await page.goto('/picks/new')
  const money = page.locator('#picks-money')
  await money.getByRole('button', { name: 'Portfolio 1' }).click()
  const follow = money.getByRole('checkbox', { name: /Keep this portfolio in step with the list/ })
  await expect(follow).toHaveCount(0)
  const rebuild = money.getByRole('checkbox', { name: /Rebuild this portfolio into the picks/ })
  await rebuild.check()
  await follow.check()
  await money.screenshot({ path: info.outputPath('follow-box.png') })
  // Left as the other tests expect it.
  await follow.uncheck()
  await rebuild.uncheck()
  await money.getByRole('button', { name: 'Portfolio 1' }).click()

  // A followed portfolio says so above its holdings, and a hand edit warns it stops.
  const status = {
    portfolios: [
      {
        portfolio: 1,
        name: 'Portfolio 1',
        picks_id: '00000000-0000-0000-0000-00000000f011',
        made_at: '2026-12-14',
        followed_on: '2026-12-15',
        final: false,
      },
    ],
    updated: [],
    notice: '',
  }
  await page.route('**/api/v1/picks/follow', (route) => route.fulfill({ json: status }))
  await page.route('**/api/v1/picks/follow/sync', (route) => route.fulfill({ json: status }))
  await page.goto('/portfolio')
  // The page remembers the portfolio last chosen; this test reads portfolio 1's.
  const picker = page.getByRole('group', { name: 'Portfolio' })
  const before = await picker.locator('button[aria-pressed="true"]').textContent()
  await picker.getByRole('button', { name: 'Portfolio 1' }).click()
  const notice = page.getByText(/These holdings follow your/)
  await expect(notice).toContainText('as of the close on Dec 15, 2026')
  await expect(page.getByRole('link', { name: 'Claude’s Picks of Dec 14, 2026' })).toHaveAttribute(
    'href',
    '/picks?list=00000000-0000-0000-0000-00000000f011',
  )
  await expect(page.getByRole('button', { name: 'Stop following' })).toBeVisible()
  await notice.screenshot({ path: info.outputPath('follow-notice.png') })
  await page.getByLabel('Portfolio name').fill('Renamed')
  await expect(page.getByText(/Saving these changes stops this portfolio following/)).toBeVisible()
  await page.getByRole('button', { name: 'Discard' }).click()
  if (before) await picker.getByRole('button', { name: before }).click()
})
