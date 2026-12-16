import { expect, test } from '@playwright/test'

/**
 * Against the real stack (playwright.live.config.ts): server-search on the C240 through the ssh
 * tunnel and the dev broker proxy. One query from the 50 benchmark queries.
 */
test('real search, real page, real overlay; no query vectors reach the browser', async ({ page }) => {
  const searchBodies: string[] = []
  page.on('response', async (r) => {
    if (r.url().endsWith('/api/search')) searchBodies.push(await r.text())
  })

  await page.goto('/')
  await page
    .getByRole('searchbox')
    .fill('contrast limited adaptive histogram equalization of infrared imagery')
  await page.keyboard.press('Enter')
  const results = page.getByRole('listitem')
  await expect(results.first()).toBeVisible()
  expect(await results.count()).toBeGreaterThan(0)

  expect(searchBodies).toHaveLength(1)
  const body = JSON.parse(searchBodies[0] ?? '{}') as Record<string, unknown>
  expect(body).not.toHaveProperty('internal')
  expect(body.request_id).toMatch(/^[0-9a-f-]{36}$/)

  const withImage = results.filter({ has: page.locator('img') }).first()
  await expect(withImage.locator('img')).toHaveJSProperty('complete', true)
  await withImage.getByRole('link').last().click()

  await expect(page.getByRole('img', { name: /^Page \d+$/ })).toBeVisible()
  await expect(page.getByRole('slider')).toBeVisible()
  const size = await page.getByTestId('overlay').evaluate((c: HTMLCanvasElement) => c.width * c.height)
  expect(size).toBeGreaterThan(100)
})
