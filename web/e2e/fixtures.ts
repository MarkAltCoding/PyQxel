// Shared setup for the browser tests: the seeded account's key, a page that fails the test
// on any uncaught error, and a page already signed in.
import { readFileSync } from 'node:fs'
import {
  test as base,
  expect,
  type APIRequestContext,
  type Page,
  type Request,
} from '@playwright/test'

/** The test account's API key, written by scripts/e2e_seed.py when the server starts. */
export function apiKey(): string {
  return readFileSync(new URL('./.data/api-key', import.meta.url), 'utf8').trim()
}

/** Signs `page` in on every load, past the advice notice shown on first use. */
export async function signIn(page: Page): Promise<void> {
  await page.addInitScript((key) => {
    localStorage.setItem('pyqxel.apiKey', key)
    localStorage.setItem('pyqxel.adviceNoticeAccepted', '2026-11-11T00:00:00Z')
  }, apiKey())
}

/** How far the page is wider than the window: above zero, it scrolls sideways. */
export function overflow(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
}

/** Where the app keeps what a person enters or chooses, for every browser they use. */
const SAVED = '/api/v1/me/saved'

/** Forgets every choice the tests' one account has saved, so a test starts as a new person
 * would, whatever the one before it chose. */
async function forgetSaved(request: APIRequestContext): Promise<void> {
  const headers = { Authorization: `Bearer ${apiKey()}` }
  const answer = await request.get(SAVED, { headers })
  expect(answer.ok(), 'the saved choices can be read').toBe(true)
  const { items } = (await answer.json()) as { items: Record<string, string> }
  const names = Object.keys(items)
  if (names.length === 0) return
  const forgotten = Object.fromEntries(names.map((name) => [name, null]))
  const cleared = await request.put(SAVED, { headers, data: { items: forgotten } })
  expect(cleared.ok(), 'the saved choices can be forgotten').toBe(true)
}

/** Notes each save `page` sends, and returns a function that ends them: it drops what the
 * page has yet to send and waits for what it is sending, since the app saves a moment
 * after each choice, which would otherwise reach the account during the next test. */
function endSaves(page: Page): () => Promise<void> {
  const sending = new Set<Request>()
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().endsWith(SAVED)) sending.add(request)
  })
  page.on('requestfinished', (request) => sending.delete(request))
  page.on('requestfailed', (request) => sending.delete(request))
  return async () => {
    if (page.isClosed()) return
    await page.evaluate(() => localStorage.removeItem('pyqxel.saved.pending')).catch(() => {})
    await expect.poll(() => sending.size, { message: 'saves still being sent' }).toBe(0)
  }
}

export const test = base.extend({
  page: async ({ page, request }, use) => {
    const errors: string[] = []
    page.on('pageerror', (error) => errors.push(error.message))
    await forgetSaved(request)
    const end = endSaves(page)
    await use(page)
    await end()
    expect(errors, 'errors thrown in the page').toEqual([])
  },
})

export { expect }
export type { Page }
