// Every way a sign-in ends leaves the browser alike: signing out here, the sign-in being
// revoked from another device, and a sign-in not kept once its tab is closed each remove
// the provider keys and the account's saved values, so a lost or shared device keeps no
// keys to spend.
import { apiKey, expect, test, type Page } from './fixtures'

const stored = (page: Page, name: string) => page.evaluate((key) => localStorage.getItem(key), name)

test('a sign-in revoked from another device leaves no keys behind', async ({
  page,
  request,
}, info) => {
  // A sign-in of this browser's own, named for this run, to revoke from "another device".
  const name = `Phone ${info.project.name} ${Date.now()}`
  const owner = { Authorization: `Bearer ${apiKey()}` }
  const made = await request.post('/api/v1/me/api-keys', { headers: owner, data: { name } })
  expect(made.ok()).toBe(true)
  const { key } = (await made.json()) as { key: string }

  await page.goto('/signin')
  await page.evaluate((signedIn) => {
    localStorage.setItem('pyqxel.apiKey', signedIn)
    localStorage.setItem('pyqxel.adviceNoticeAccepted', '2026-11-11T00:00:00Z')
    localStorage.setItem('pyqxel.providerKeys', JSON.stringify({ finnhub: 'a-finnhub-key' }))
  }, key)
  await page.goto('/settings/account')
  await expect(page.locator('#sign-ins')).toBeVisible()
  await expect.poll(() => stored(page, 'pyqxel.saved.owner')).not.toBeNull()

  const listed = (await (await request.get('/api/v1/me/api-keys', { headers: owner })).json()) as {
    id: string
    name: string
  }[]
  const id = listed.find((item) => item.name === name)?.id
  expect(id).toBeTruthy()
  const revoked = await request.delete(`/api/v1/me/api-keys/${id}`, { headers: owner })
  expect(revoked.status()).toBe(204)

  // Its next request is refused, which signs this browser out as signing out would.
  await page.reload()
  await expect(page).toHaveURL(/\/signin/)
  await expect.poll(() => stored(page, 'pyqxel.apiKey')).toBeNull()
  await expect.poll(() => stored(page, 'pyqxel.providerKeys')).toBeNull()
  await expect.poll(() => stored(page, 'pyqxel.saved.owner')).toBeNull()
})

test('a sign-in not kept leaves no keys once its tab is closed', async ({ page }) => {
  // What a sign-in with "Keep me signed in" off leaves: no key, but the keys added.
  await page.goto('/signin')
  await page.evaluate(() => {
    localStorage.setItem('pyqxel.providerKeys', JSON.stringify({ finnhub: 'a-finnhub-key' }))
    localStorage.setItem('pyqxel.saved.owner', 'someone')
    localStorage.setItem('pyqxel.screener.filters', '{}')
  })
  await page.reload()

  await expect.poll(() => stored(page, 'pyqxel.providerKeys')).toBeNull()
  await expect.poll(() => stored(page, 'pyqxel.screener.filters')).toBeNull()
})

test('a signed-out visitor’s own theme stays', async ({ page }) => {
  await page.goto('/signin')
  await page.evaluate(() => localStorage.setItem('pyqxel.theme', 'dark'))
  await page.reload()

  expect(await stored(page, 'pyqxel.theme')).toBe('dark')
})
