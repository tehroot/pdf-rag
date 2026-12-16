import { readFileSync } from 'node:fs'
import { expect, test, type Locator, type Page } from '@playwright/test'

const fixture = (name: string) => readFileSync(new URL(`./fixtures/${name}`, import.meta.url))
const search = JSON.parse(fixture('search.json').toString()) as { request_id: string }
const DOC = '6f1c0c3e-1111-5222-8333-444455556666'

/**
 * The production CSP (csp.txt) comes from the preview server. Every test collects CSP violations
 * from the first script on, and fails if there is one.
 */
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    const w = window as unknown as { __csp: string[] }
    w.__csp = []
    document.addEventListener('securitypolicyviolation', (e) =>
      w.__csp.push(`${e.violatedDirective} ${e.blockedURI}`),
    )
  })
})

test.afterEach(async ({ page }) => {
  const violations = await page.evaluate(() => (window as unknown as { __csp?: string[] }).__csp ?? [])
  expect(violations, 'CSP violations').toEqual([])
})

/** The public map files: the synthetic generation t0 of e2e/fixtures/map (not a real map). */
async function mockMap(page: Page, current = 't0') {
  const requests: string[] = []
  await page.route('**/map/**', async (route) => {
    const path = new URL(route.request().url()).pathname.replace(/^\/map\//, '')
    requests.push(path)
    if (path === 'current.json')
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ generation: current }),
      })
    try {
      await route.fulfill({ status: 200, body: fixture(`map/${path}`) })
    } catch {
      await route.fulfill({ status: 404 })
    }
  })
  return requests
}

/** The screen point of a map-space position, from the view on the map element. */
async function screenPoint(map: Locator, x: number, y: number): Promise<{ x: number; y: number }> {
  const box = (await map.boundingBox())!
  const view = JSON.parse((await map.getAttribute('data-view'))!) as { target: number[]; zoom: number }
  const k = 2 ** view.zoom
  return {
    x: box.x + box.width / 2 + (x * 512 - (view.target[0] ?? 0)) * k,
    y: box.y + box.height / 2 + (y * 512 - (view.target[1] ?? 0)) * k,
  }
}

/** The mocked broker. It records every search body, so a test can check what the browser sent. */
async function mockApi(page: Page, opts: { search?: [number, string]; overlay?: [number, string] } = {}) {
  await mockMap(page)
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

test('the map of the live generation shows before a search', async ({ page }) => {
  await mockApi(page)
  const requests = await mockMap(page)
  await page.goto('/')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  await expect(map).toHaveAttribute('data-marks', '0')
  const tiles = () => requests.filter((r) => r.startsWith('t0/tiles/') && r.endsWith('.bin'))
  await expect.poll(() => tiles().length).toBeGreaterThan(0)
  // every tile the map asks for is listed in tiles/index.json (no blind requests)
  const index = JSON.parse(fixture('map/t0/tiles/index.json').toString()) as {
    levels: Record<string, [number, number][]>
  }
  const listed = new Set(
    Object.entries(index.levels).flatMap(([z, ts]) => ts.map(([x, y]) => `t0/tiles/${z}/${x}/${y}.bin`)),
  )
  for (const t of tiles()) expect(listed.has(t), t).toBe(true)
})

test('search: numbered marks, the list and the map linked, a mark opens its hit', async ({ page }) => {
  await mockApi(page, { search: [200, 'search-map.json'] })
  await page.goto('/?q=infrared')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-marks', '3')
  await expect(page.getByTestId('not-on-map')).toHaveText('1 of 4 results are not on the map.')

  // list → map
  await page.locator('li[data-rank="2"]').hover()
  await expect(map).toHaveAttribute('data-active-rank', '2')

  // map → list: the pointer on mark 3 marks row 3
  const p3 = await screenPoint(map, 0.25, 0.75)
  await page.mouse.move(p3.x, p3.y)
  await expect(map).toHaveAttribute('data-active-rank', '3')

  await page.mouse.click(p3.x, p3.y)
  await expect(page).toHaveURL(
    /\/page\/11111111-2222-5333-8444-555555555555\/7\?rid=0193f6a2-7b5c-7d3e-9f10-0000000000aa/,
  )
})

test('a click on a dot opens its page through the page table (M6), without an overlay', async ({ page }) => {
  await mockApi(page)
  // the page (0a0b0c0d…, 1) is at (0.60, 0.35) in t0; zoom 3 = the level that holds all pages
  await page.goto('/?mx=0.6&my=0.35&mz=3')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const p = await screenPoint(map, 0.6, 0.35)
  await expect(async () => {
    await page.mouse.click(p.x, p.y)
    await expect(page).toHaveURL(/\/page\/0a0b0c0d-1111-5222-8333-444455556666\/1$/, { timeout: 1000 })
  }).toPass({ timeout: 15_000 })
})

test('the drawn generation follows the response (L3), not current.json', async ({ page }) => {
  await mockApi(page, { search: [200, 'search-map.json'] })
  const requests = await mockMap(page, 'g-old')
  await page.goto('/?q=infrared')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  await expect(map).toHaveAttribute('data-marks', '3')
  expect(requests).toContain('t0/meta.json')
})

test('the production CSP is active in this e2e (an inline script is blocked)', async ({ page }) => {
  await mockApi(page)
  const res = await page.goto('/')
  expect(res?.headers()['content-security-policy']).toBe(fixture('../../csp.txt').toString().trim())
  // Code that Playwright evaluates is exempt from CSP; a script element the page adds is not.
  const ran = await page.evaluate(async () => {
    const s = document.createElement('script')
    s.textContent = 'window.__inlineRan = true'
    document.head.appendChild(s)
    await new Promise((r) => setTimeout(r, 50))
    return (window as unknown as { __inlineRan?: boolean }).__inlineRan === true
  })
  expect(ran).toBe(false)
  const violations = await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp)
  expect(violations.some((v) => v.startsWith('script-src'))).toBe(true)
  // that violation was on purpose; clear it for the afterEach
  await page.evaluate(() => ((window as unknown as { __csp: string[] }).__csp = []))
})
