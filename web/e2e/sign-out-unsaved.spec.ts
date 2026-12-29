// Signing out by hand with work for Claude outside the app that is in no saved list: the
// person chooses whether it stays for them on this device, and a sign-in that ends by
// itself never removes it.
import { apiKey, expect, test, type Page } from './fixtures'

const PROMPT = { request: {}, context: { note: 'my holdings' } }

/** Signs in with a key of this test's own, since signing out revokes it. */
async function signIn(page: Page, name: string): Promise<{ key: string; id: string }> {
  const owner = { Authorization: `Bearer ${apiKey()}` }
  const made = await page.request.post('/api/v1/me/api-keys', { headers: owner, data: { name } })
  expect(made.ok()).toBe(true)
  const { key } = (await made.json()) as { key: string }
  const all = await page.request.get('/api/v1/me/api-keys', { headers: owner })
  const id = ((await all.json()) as { id: string; name: string }[]).find((k) => k.name === name)!.id
  await page.goto('/signin')
  await enter(page, key)
  return { key, id }
}

async function enter(page: Page, key: string) {
  await page.evaluate((signedIn) => {
    localStorage.setItem('pyqxel.apiKey', signedIn)
    localStorage.setItem('pyqxel.adviceNoticeAccepted', '2026-11-11T00:00:00Z')
  }, key)
  await page.goto('/markets')
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('pyqxel.saved.owner')))
    .not.toBeNull()
}

const keep = (page: Page) =>
  page.evaluate((prompt) => {
    const account = localStorage.getItem('pyqxel.saved.owner')
    localStorage.setItem(`pyqxel.exportedPrompt.@${account}.picks`, JSON.stringify(prompt))
    localStorage.setItem(`pyqxel.exportedPrompt.@${account}.picks.answer`, '"my answer"')
  }, PROMPT)

const kept = (page: Page) =>
  page.evaluate(
    () =>
      Object.keys(localStorage).filter((key) => key.startsWith('pyqxel.exportedPrompt.')).length,
  )

test('signing out with an unsaved answer asks whether to keep it', async ({ page }, info) => {
  await signIn(page, `Keep ${info.project.name} ${Date.now()}`)
  await keep(page)
  await page.reload()
  const out = page.locator('.topbar-actions').getByRole('button', { name: 'Sign out' })

  await out.click()
  const dialog = page.getByRole('alertdialog', { name: 'Sign out with unsaved work?' })
  await expect(dialog).toContainText(
    'an answer from Claude that you have not saved and a prompt whose answer you have not saved',
  )
  await page.screenshot({ path: info.outputPath('sign-out.png') })
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toBeHidden()
  await expect(page).toHaveURL(/\/markets/)

  await out.click()
  await dialog.getByRole('button', { name: 'Keep and sign out' }).click()
  await expect(page).toHaveURL(/\/signin/)
  expect(await kept(page)).toBe(2)

  // Its owner finds it again, and can remove it on the way out.
  await enter(page, (await signIn(page, `Again ${info.project.name} ${Date.now()}`)).key)
  await page.goto('/picks/new')
  await expect(page.getByLabel('Claude’s answer')).toHaveValue('my answer')
  await out.click()
  await dialog.getByRole('button', { name: 'Remove and sign out' }).click()
  await expect(page).toHaveURL(/\/signin/)
  expect(await kept(page)).toBe(0)
})

test('signing out with nothing unsaved asks nothing', async ({ page }, info) => {
  await signIn(page, `Plain ${info.project.name} ${Date.now()}`)
  await page.locator('.topbar-actions').getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/signin/)
})

test('a sign-in ended from another device keeps unsaved work', async ({ page }, info) => {
  const { id } = await signIn(page, `Ended ${info.project.name} ${Date.now()}`)
  await keep(page)
  const owner = { Authorization: `Bearer ${apiKey()}` }
  expect((await page.request.delete(`/api/v1/me/api-keys/${id}`, { headers: owner })).ok()).toBe(
    true,
  )
  await page.reload()
  await expect(page).toHaveURL(/\/signin/)
  expect(await kept(page)).toBe(2)
})
