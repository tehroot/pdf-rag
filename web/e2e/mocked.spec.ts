import { readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'

const fixture = (name: string) => readFileSync(new URL(`./fixtures/${name}`, import.meta.url))
const search = JSON.parse(fixture('search.json').toString()) as { request_id: string }
const DOC = '6f1c0c3e-1111-5222-8333-444455556666'

/** The mocked broker. It records every search body, so a test can check what the browser sent. */
async function mockApi(page: Page, opts: { search?: [number, string]; overlay?: [number, string] } = {}) {
  const bodies: unknown[] = []
  await page.route('**/api/search', async (route) => {
    bodies.push(route.request().postDataJSON())
    const [status, file] = opts.search ?? [200, 'search.json']
    await route.fulfill({ status, contentType: 'application/json', body: fixture(file) })
  })
  await page.route('**/api/page/**', (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') }),
  )
  await page.route('**/api/overlay/**', async (route) => {
    const [status, file] = opts.overlay ?? [200, 'overlay.json']
    await route.fulfill({ status, contentType: 'application/json', body: fixture(file) })
  })
  return bodies
}

test('search → result list → page with the overlay', async ({ page }) => {
  const bodies = await mockApi(page)
  await page.goto('/')
  await page.getByRole('searchbox', { name: 'Search the archive' }).fill('infrared histogram')
  await page.keyboard.press('Enter')

  await expect(page).toHaveURL(/\?q=infrared\+histogram$/)
  const results = page.getByRole('listitem')
  await expect(results).toHaveCount(3)
  // the browser sends only PublicSearchRequest fields; request_id is the broker's
  expect(bodies).toEqual([{ query: 'infrared histogram', mode: 'auto' }])
  const thumb = results.first().locator('img')
  await expect(thumb).toHaveJSProperty('complete', true)
  expect(await thumb.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(120)

  await page.getByRole('link', { name: 'ADA459530' }).click()
  await expect(page).toHaveURL(new RegExp(`/page/${DOC}/4\\?rid=${search.request_id}&q=infrared`))
  await expect(page.getByRole('img', { name: 'Page 4' })).toBeVisible()
  const canvas = page.getByTestId('overlay')
  await expect(canvas).toHaveJSProperty('width', 6)
  await expect(canvas).toHaveJSProperty('height', 8)
  // square 7 (row 1, col 1) has value 255: a fully yellow pixel
  const px = await canvas.evaluate((c: HTMLCanvasElement) =>
    Array.from(c.getContext('2d')!.getImageData(1, 1, 1, 1).data),
  )
  expect(px).toEqual([255, 255, 0, 210])

  await page.getByRole('slider').fill('20')
  await expect(canvas).toHaveCSS('opacity', '0.2')

  await page.getByRole('link', { name: 'Back to results' }).click()
  await expect(page.getByRole('listitem')).toHaveCount(3)
})

test('a busy service shows the contract message', async ({ page }) => {
  await mockApi(page, { search: [503, 'error-busy.json'] })
  await page.goto('/?q=radar')
  await expect(page.getByText('The service is busy. Retry later.')).toBeVisible({ timeout: 10_000 })
})

test('an expired highlight is explained, and the page still shows', async ({ page }) => {
  await mockApi(page, { overlay: [404, 'error-query-expired.json'] })
  await page.goto(`/page/${DOC}/4?rid=${search.request_id}`)
  await expect(page.getByText(/has expired/)).toBeVisible()
  await expect(page.getByRole('img', { name: 'Page 4' })).toBeVisible()
})

test('a page opened without a request id loads no overlay', async ({ page }) => {
  let overlayCalls = 0
  await mockApi(page)
  page.on('request', (r) => {
    if (r.url().includes('/api/overlay/')) overlayCalls++
  })
  await page.goto(`/page/${DOC}/2`)
  await expect(page.getByRole('img', { name: 'Page 2' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Previous page' })).toHaveAttribute('href', `/page/${DOC}/1`)
  expect(overlayCalls).toBe(0)
})

test('an unknown address shows "Page not found."', async ({ page }) => {
  await page.goto('/no/such/view')
  await expect(page.getByText('Page not found.')).toBeVisible()
})
