import { readFileSync } from 'node:fs'
import { expect, test, type Locator, type Page } from '@playwright/test'

const fixture = (name: string) => readFileSync(new URL(`./fixtures/${name}`, import.meta.url))
const search = JSON.parse(fixture('search.json').toString()) as { request_id: string }
const DOC = '6f1c0c3e-1111-5222-8333-444455556666'

/**
 * The production CSP (csp.txt) comes from the preview server. Every test collects CSP violations
 * from the first script on, and fails if there is one.
 */
test.beforeEach(async ({ page }, testInfo) => {
  // The search terms are accepted (plan search-terms-v1), except in the tests of the gate.
  if (!testInfo.titlePath.some((t) => t.startsWith('search terms')))
    await page.addInitScript(() => localStorage.setItem('pdf-rag.terms', 'terms-v1'))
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

/** The page-image copies at the site root (/pages/...), not the map's page shards (/map/<g>/pages/). */
const PAGE_COPY = /^https?:\/\/[^/]+\/pages\//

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

/** names.json of t0 (page-type add-on, plan page-type-v1 §5.1) */
const T0_NAMES = JSON.parse(fixture('map/t0/names.json').toString()) as {
  types: { code: number; name: string; pages: number }[]
  topics: { name: string; type: string | null }[]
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
async function mockApi(
  page: Page,
  opts: { search?: [number, string]; overlay?: [number, string]; health?: string } = {},
) {
  await mockMap(page)
  const bodies: unknown[] = []
  // no health route by default (as the dev server): the status line does not show
  await page.route('**/api/health', (route) =>
    opts.health
      ? route.fulfill({ status: 200, contentType: 'application/json', body: fixture(opts.health) })
      : route.fulfill({ status: 404 }),
  )
  await page.route('**/api/search', async (route) => {
    bodies.push(route.request().postDataJSON())
    const [status, file] = opts.search ?? [200, 'search.json']
    await route.fulfill({ status, contentType: 'application/json', body: fixture(file) })
  })
  await page.route('**/api/page/**', (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') }),
  )
  // no page copy yet by default (as S3 behind CloudFront: 403): the images use the broker path
  await page.route(PAGE_COPY, (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/xml',
      body: '<Error><Code>AccessDenied</Code></Error>',
    }),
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
  expect(bodies).toEqual([{ query: 'infrared histogram', mode: 'auto', top_k: 5, terms: 'terms-v1' }])
  const thumb = results.first().locator('img')
  await expect(thumb).toHaveJSProperty('complete', true)
  expect(await thumb.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(120)

  await page.getByRole('link', { name: 'ADA459530' }).click()
  await expect(page).toHaveURL(new RegExp(`/page/${DOC}/4\\?rid=${search.request_id}&q=infrared`))
  await expect(page.getByRole('img', { name: 'Page 4' })).toBeVisible()
  const canvas = page.getByTestId('overlay')
  await expect(canvas).toHaveJSProperty('width', 6)
  await expect(canvas).toHaveJSProperty('height', 8)
  // square 7 (row 1, col 1) has value 255: the darkest color of the ramp
  const px = await canvas.evaluate((c: HTMLCanvasElement) =>
    Array.from(c.getContext('2d')!.getImageData(1, 1, 1, 1).data),
  )
  expect(px).toEqual([128, 0, 38, 235])

  await page.getByRole('slider').fill('20')
  await expect(canvas.locator('..')).toHaveCSS('opacity', '0.2')

  await page.getByRole('link', { name: 'Back to results' }).click()
  await expect(page.getByRole('listitem')).toHaveCount(3)
})

test('a busy service shows the contract message', async ({ page }) => {
  await mockApi(page, { search: [503, 'error-busy.json'] })
  await page.goto('/?q=radar')
  await expect(page.getByText('The search service is busy. Try again in a few seconds.')).toBeVisible()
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

test('search: numbered marks, the list and the map linked; a mark selects its hit, Open opens it', async ({
  page,
}) => {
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

  // a click SELECTS the hit (M7): URL, card, the row stays marked; nothing opens yet
  await page.mouse.click(p3.x, p3.y)
  await expect(page).toHaveURL(/[?&]hit=3/)
  const card = page.getByTestId('selection-card')
  await expect(card).toContainText('3. Untitled document')
  await expect(card).toContainText('page 7')
  await page.mouse.move(5, 5)
  await expect(map).toHaveAttribute('data-active-rank', '3')
  await expect(page.locator('li[data-rank="3"]')).toHaveClass(/active/)

  // Open opens the hit with its request id (overlay)
  await card.getByRole('button', { name: 'Open' }).click()
  await expect(page).toHaveURL(
    /\/page\/11111111-2222-5333-8444-555555555555\/7\?rid=0193f6a2-7b5c-7d3e-9f10-0000000000aa/,
  )
})

test('a dot: hover shows its topic; a click selects it (ring, card with accession); Open page, Enter or a double click opens', async ({
  page,
}) => {
  await mockApi(page)
  // the page (0a0b0c0d…, 1) is at (0.60, 0.35) in t0; zoom 3 = the level that holds all pages
  await page.goto('/?mx=0.6&my=0.35&mz=3')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const p = await screenPoint(map, 0.6, 0.35)
  // t0 has names.json (page-type add-on): the hover label is the topic name
  const terms = new Set(
    T0_NAMES.topics.map((t) => (t.type && t.type !== t.name ? `${t.name} · ${t.type}` : t.name)),
  )

  // hover: the topic label
  await expect(async () => {
    await page.mouse.move(p.x - 1, p.y)
    await page.mouse.move(p.x, p.y)
    await expect(page.getByTestId('hover-label')).toBeVisible({ timeout: 500 })
  }).toPass({ timeout: 15_000 })
  expect(terms.has((await page.getByTestId('hover-label').textContent()) ?? '')).toBe(true)

  // click: select, no navigation
  await page.mouse.click(p.x, p.y)
  await expect(page).toHaveURL(/[?&]sel=\d+_0\.6\d*_0\.35\d*_\d+/)
  expect(page.url()).not.toMatch(/\/page\//)
  const card = page.getByTestId('selection-card')
  await expect(card).toContainText('ADB123456, page 1')
  await expect(card).toContainText(/Topic: \w/)

  // Open page → the page view without an overlay (no rid)
  await card.getByRole('button', { name: 'Open page' }).click()
  await expect(page).toHaveURL(/\/page\/0a0b0c0d-1111-5222-8333-444455556666\/1$/)

  // back: the selection is in the URL, so the ring and the card return; Enter on the map opens
  await page.goBack()
  await expect(card).toContainText('ADB123456, page 1')
  await map.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/page\/0a0b0c0d-1111-5222-8333-444455556666\/1$/)

  // a double click opens at once
  await page.goto('/?mx=0.6&my=0.35&mz=3')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const q = await screenPoint(map, 0.6, 0.35)
  // the tiles load after the page: repeat until the double click lands on the dot
  await expect(async () => {
    await page.mouse.dblclick(q.x, q.y)
    await expect(page).toHaveURL(/\/page\/0a0b0c0d-1111-5222-8333-444455556666\/1$/, { timeout: 1000 })
  }).toPass({ timeout: 15_000 })
})

test('Escape and a click on the empty map clear the selection; Escape then leaves the full map', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/?mx=0.6&my=0.35&mz=3&map=full')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const p = await screenPoint(map, 0.6, 0.35)
  await expect(async () => {
    await page.mouse.click(p.x, p.y)
    await expect(page).toHaveURL(/[?&]sel=/, { timeout: 1000 })
  }).toPass({ timeout: 15_000 })
  await expect(page.getByTestId('selection-card')).toBeVisible()

  await page.keyboard.press('Escape')
  await expect(page).not.toHaveURL(/[?&]sel=/)
  await expect(page).toHaveURL(/map=full/) // still the full map
  await page.keyboard.press('Escape')
  await expect(page).not.toHaveURL(/map=full/)

  // a click on an empty corner clears it too
  await page.goto('/?mx=0.6&my=0.35&mz=3')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const q = await screenPoint(map, 0.6, 0.35)
  await expect(async () => {
    await page.mouse.click(q.x, q.y)
    await expect(page).toHaveURL(/[?&]sel=/, { timeout: 1000 })
  }).toPass({ timeout: 15_000 })
  const box = (await map.boundingBox())!
  await page.mouse.click(box.x + 3, box.y + 3)
  await expect(page).not.toHaveURL(/[?&]sel=/)
  await expect(page.getByTestId('selection-card')).toHaveCount(0)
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

test('list and grid at depth 100: virtualized rows, lazy thumbnails, keyboard switch, URL', async ({
  page,
}) => {
  await mockApi(page, { search: [200, 'search-100.json'] })
  const thumbs = new Set<string>()
  page.on('request', (r) => {
    if (r.url().includes('/api/page/')) thumbs.add(r.url())
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/?q=infrared')

  // the visual side ranked 20 pages of 100 hits (visual_depth): the note says so
  await expect(page.getByTestId('visual-depth')).toHaveText(
    'The image match covers only the top 20 pages. The text match ranks the other results.',
  )

  // list (the default): only some of the 100 rows are in the DOM, each knows its place in the set
  const rows = page.locator('ol li[data-rank]')
  await expect(rows.first()).toBeVisible()
  expect(await rows.count()).toBeLessThan(100)
  await expect(rows.first()).toHaveAttribute('aria-setsize', '100')
  await expect(page.getByRole('radio', { name: 'List' })).toBeChecked()

  // keyboard: Tab into the control, arrow key to Grid
  await page.getByRole('radio', { name: 'List' }).focus()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('radio', { name: 'Grid' })).toBeChecked()
  await expect(page).toHaveURL(/[?&]view=grid/)

  const cards = page.locator('[role="listitem"][data-rank]')
  await expect(cards.first()).toBeVisible()
  expect(await cards.count()).toBeLessThan(100)
  const before = thumbs.size
  expect(before).toBeLessThan(100)

  // scroll to the end: the last card mounts, more thumbnails load
  await expect(async () => {
    await page.mouse.wheel(0, 4000)
    await expect(page.locator('[data-rank="100"]')).toBeVisible({ timeout: 500 })
  }).toPass({ timeout: 15_000 })
  expect(thumbs.size).toBeGreaterThan(before)
  await expect(page.locator('[data-rank="100"]')).toHaveAttribute('aria-posinset', '100')

  // a card opens its page view with the request id
  await page.locator('[data-rank="100"]').getByRole('link').click()
  await expect(page).toHaveURL(/\/page\/.+\/100\?rid=0193f6a2-7b5c-7d3e-9f10-0000000000dd&q=infrared$/)

  // the view stays in the URL across a reload; List removes the parameter
  await page.goto('/?q=infrared&view=grid')
  await expect(page.getByRole('radio', { name: 'Grid' })).toBeChecked()
  // the thumbnails load while the click happens (CI): click until the List view is on
  await expect(async () => {
    await page.getByRole('radio', { name: 'List' }).click()
    await expect(page.getByRole('radio', { name: 'List' })).toBeChecked({ timeout: 1000 })
  }).toPass({ timeout: 10_000 })
  await expect(page).not.toHaveURL(/view=/)
})

test('a result click while the map URL write waits opens the page and stays there', async ({
  page,
  browserName,
}) => {
  // CPU throttling is a Chromium (CDP) feature
  test.skip(browserName !== 'chromium', 'needs CDP')
  await mockApi(page)
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/?q=infrared')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  const rows = page.locator('ol li[data-rank]')
  await expect(rows).toHaveCount(3)
  const page2 = new RegExp('/page/0a0b0c0d-1111-5222-8333-444455556666/1\\?')
  // A slow CPU makes the route render late: the map's 400 ms URL write can then fire after the
  // URL is /page/... and before the search page unmounts (BrowserRouter renders in a transition).
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 6 })
  for (let i = 0; i < 3; i++) {
    const box = (await map.boundingBox())!
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    await page.mouse.wheel(0, i % 2 ? 150 : -150) // a new map view: its URL write waits 400 ms
    await rows.nth(1).getByRole('link', { name: 'Infrared focal plane arrays' }).click()
    await expect(page).toHaveURL(page2)
    // longer than the URL write delay: the page view must stay
    await page.waitForTimeout(1200)
    await expect(page).toHaveURL(page2)
    await page.goBack()
    await expect(rows).toHaveCount(3)
  }
})

test('the map is resizable (drag, keys, double click) and expands to the full width', async ({ page }) => {
  await mockApi(page, { search: [200, 'search-map.json'] })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/?q=infrared')
  const aside = page.getByRole('complementary', { name: 'Map of the archive' })
  const handle = page.getByRole('separator', { name: 'Resize the results and the map' })
  await expect(page.getByTestId('map')).toBeVisible()
  const w0 = (await aside.boundingBox())!.width

  // drag the handle 250 px to the left: the map grows by about that much
  const h = (await handle.boundingBox())!
  await page.mouse.move(h.x + h.width / 2, h.y + 200)
  await page.mouse.down()
  await page.mouse.move(h.x + h.width / 2 - 250, h.y + 200, { steps: 8 })
  await page.mouse.up()
  const w1 = (await aside.boundingBox())!.width
  expect(w1 - w0).toBeGreaterThan(200)
  expect(w1 - w0).toBeLessThan(300)
  // the map canvas follows its box
  await expect
    .poll(async () => (await page.locator('[data-testid="map"] canvas').first().boundingBox())!.width)
    .toBeGreaterThan(w1 - 30)

  // the width is a preference of this browser: it survives a reload
  await page.reload()
  await expect(page.getByTestId('map')).toBeVisible()
  expect(Math.abs((await aside.boundingBox())!.width - w1)).toBeLessThan(5)

  // keyboard: two steps to the right = the results grow by 10 %, the map shrinks
  const before = Number(await handle.getAttribute('aria-valuenow'))
  await handle.focus()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  await expect(handle).toHaveAttribute('aria-valuenow', String(before + 10))
  await handle.dblclick()
  await expect(handle).toHaveAttribute('aria-valuenow', '50')

  // expand: the map takes the full width, the results hide; the state is in the URL
  await page.getByRole('button', { name: 'Expand map' }).click()
  await expect(page).toHaveURL(/[?&]map=full/)
  await expect(page.getByRole('searchbox')).toBeHidden()
  await expect.poll(async () => (await aside.boundingBox())!.width).toBeGreaterThan(1150)
  await expect(handle).toHaveCount(0)

  // Escape (or "Show results") returns
  await page.keyboard.press('Escape')
  await expect(page).not.toHaveURL(/map=full/)
  await expect(page.getByRole('searchbox')).toBeVisible()
  await page.getByRole('button', { name: 'Expand map' }).click()
  await page.getByRole('button', { name: 'Show results' }).click()
  await expect(page.getByRole('searchbox')).toBeVisible()
})

test('a busy page route (503) is retried: the thumbnail and the page image still load', async ({ page }) => {
  await mockApi(page)
  // the first two answers for each image are 503 busy, as when the page slots are full
  const tries = new Map<string, number>()
  await page.route('**/api/page/**', async (route) => {
    const url = route.request().url()
    const n = (tries.get(url) ?? 0) + 1
    tries.set(url, n)
    if (n <= 2)
      return route.fulfill({
        status: 503,
        contentType: 'application/json',
        headers: { 'Retry-After': '1' },
        body: fixture('error-busy.json'),
      })
    await route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
  })
  await page.goto('/?q=infrared')
  const thumb = page.getByRole('listitem').first().locator('img')
  await expect
    .poll(() => thumb.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth), { timeout: 10_000 })
    .toBe(120)
  await page.getByRole('link', { name: 'ADA459530' }).click()
  const pageImage = page.getByRole('img', { name: 'Page 4' })
  await expect
    .poll(() => pageImage.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth), {
      timeout: 10_000,
    })
    .toBe(120)
  await expect(page.getByText('This page has no image.')).toHaveCount(0)
})

test('document path (M7 kind 2): selecting a dot or a hit draws its document in page order', async ({
  page,
}) => {
  const requests: string[] = []
  page.on('request', (r) => {
    if (r.url().includes('/map/t0/docpaths/')) requests.push(new URL(r.url()).pathname)
  })
  await mockApi(page, { search: [200, 'search-map.json'] })
  // no search here: in search-map.json the mark of hit 2 sits on this very dot (marks are on top)
  await page.goto('/?mx=0.6&my=0.35&mz=3')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')

  // a dot: the page (0a0b0c0d…, 1) at (0.60, 0.35); its document has 15 pages
  const p = await screenPoint(map, 0.6, 0.35)
  await expect(async () => {
    await page.mouse.click(p.x, p.y)
    await expect(page).toHaveURL(/[?&]sel=/, { timeout: 1000 })
  }).toPass({ timeout: 15_000 })
  await expect(map).toHaveAttribute('data-path-pages', '15', { timeout: 15_000 })
  await expect(page.getByTestId('selection-card')).toContainText('Document: 15 pages on the map', {
    timeout: 15_000,
  })
  // its own shard, plus the shards of at most 10 related documents (shown by default)
  expect(requests).toContain('/map/t0/docpaths/0a.bin')
  expect(new Set(requests).size).toBeLessThanOrEqual(11)
  expect(requests.length).toBe(new Set(requests).size) // each shard once (cached)

  // a search mark: its hit's document (6f1c0c3e…)
  await page.goto('/?q=infrared&hit=1')
  await expect(map).toHaveAttribute('data-path-pages', '15', { timeout: 15_000 })
  await expect(page.getByTestId('selection-card')).toContainText('Document: 15 pages on the map', {
    timeout: 15_000,
  })

  // Escape clears the selection and the path
  await page.keyboard.press('Escape')
  await expect(map).toHaveAttribute('data-path-pages', '0')
})

test('no relations.json (404): no document path, the card has no document line', async ({ page }) => {
  await mockApi(page)
  await page.route('**/map/t0/relations.json', (r) => r.fulfill({ status: 404 }))
  await page.goto('/?mx=0.6&my=0.35&mz=3&sel=489_0.60000_0.35000_5')
  const map = page.getByTestId('map')
  await expect(page.getByTestId('selection-card')).toContainText('ADB123456, page 1')
  await expect(map).toHaveAttribute('data-path-pages', '0')
  await expect(page.getByTestId('selection-card')).not.toContainText('Document:')
})

test('topic interest filter (M7 step 1b): words, all words, uncheck, region, reload, with a search, clear', async ({
  page,
}) => {
  await mockApi(page, { search: [200, 'search-map.json'] })
  await page.goto('/')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-generation', 't0')
  await expect(map).toHaveAttribute('data-emphasis', '')

  await page.getByRole('button', { name: 'Topics' }).click()
  const panel = page.getByTestId('topics-panel')
  const words = panel.getByRole('searchbox')

  // t0 topics: 1 = radar, aperture; 3 = kalman, navigation
  await words.fill('radar')
  await expect(panel.getByTestId('topics-count')).toHaveText('1 of 1 topics chosen')
  await expect(map).toHaveAttribute('data-emphasis', '1')
  await words.fill('radar kal')
  await expect(map).toHaveAttribute('data-emphasis', '1,3')
  await expect(page).toHaveURL(/tq=radar\+kal.*topics=1%2C3|topics=1%2C3.*tq=radar\+kal/)

  // all words: no topic has both
  // the state comes from the URL (a router transition): click, then wait for the new state
  await panel.getByRole('checkbox', { name: 'All words' }).click()
  await expect(panel.getByRole('checkbox', { name: 'All words' })).toBeChecked()
  await expect(panel.getByText('No topic matches.')).toBeVisible()
  await expect(map).toHaveAttribute('data-emphasis', '')
  await panel.getByRole('checkbox', { name: 'All words' }).click()
  await expect(panel.getByRole('checkbox', { name: 'All words' })).not.toBeChecked()
  await expect(map).toHaveAttribute('data-emphasis', '1,3')

  // drop a wrong match
  await panel.getByRole('checkbox', { name: /radar, aperture/ }).click()
  await expect(panel.getByRole('checkbox', { name: /radar, aperture/ })).not.toBeChecked()
  await expect(map).toHaveAttribute('data-emphasis', '3')
  await expect(panel.getByTestId('topics-count')).toHaveText('1 of 2 topics chosen')

  // a region adds its topics (region 0 = topics 0, 1, 2), all of them chosen
  await panel.getByRole('combobox').selectOption('0')
  await expect(map).toHaveAttribute('data-emphasis', '0,1,2,3')

  // the filter is in the URL: a reload restores it, with the panel open
  await page.reload()
  await expect(page.getByTestId('topics-panel')).toBeVisible()
  await expect(map).toHaveAttribute('data-emphasis', '0,1,2,3')

  // with a search: the hit topics (2, 5, 7) and the chosen topics keep their color together
  const url = new URL(page.url())
  url.searchParams.set('q', 'infrared')
  await page.goto(url.pathname + url.search)
  await expect(map).toHaveAttribute('data-marks', '3')
  await expect(map).toHaveAttribute('data-emphasis', '0,1,2,3,5,7')

  // clear the filter: only the hit topics remain
  await page.getByTestId('topics-panel').getByRole('button', { name: 'Clear the topic filter' }).click()
  await expect(page).not.toHaveURL(/topics=/)
  await expect(map).toHaveAttribute('data-emphasis', '2,5,7')
})

test('Relations (M7 step 3): panel kinds, page edges, hops, strength, scope, related documents, focus', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/?mx=0.6&my=0.35&mz=3&sel=489_0.60000_0.35000_5')
  const map = page.getByTestId('map')
  await expect(page.getByTestId('selection-card')).toContainText('ADB123456, page 1')

  // the panel offers the kinds of relations.json; the topic links are off by default
  await page.getByRole('button', { name: 'Relations' }).click()
  const panel = page.getByTestId('relations-panel')
  for (const k of ['Similar pages', 'Same document', 'Related documents'])
    await expect(panel.getByRole('checkbox', { name: k })).toBeChecked()
  await expect(panel.getByRole('checkbox', { name: 'Topic links' })).not.toBeChecked()

  // kind 1: the selected page's 10 neighbors; 2 hops adds theirs (capped at 200)
  await expect(map).toHaveAttribute('data-edges', '10')
  await panel.getByRole('radio', { name: /^2/ }).click()
  await expect.poll(async () => Number(await map.getAttribute('data-edges'))).toBeGreaterThan(10)
  expect(Number(await map.getAttribute('data-edges'))).toBeLessThanOrEqual(200)
  await expect(page).toHaveURL(/hops=2/)
  await panel.getByRole('radio', { name: /^1/ }).click()
  await expect(map).toHaveAttribute('data-edges', '10')

  // minimum strength: fewer lines
  await panel.getByRole('slider').fill('0.95')
  await expect.poll(async () => Number(await map.getAttribute('data-edges'))).toBeLessThan(10)
  await panel.getByRole('slider').fill('0')
  await expect(map).toHaveAttribute('data-edges', '10')

  // scope: only neighbors in the selected topic
  await panel.getByRole('combobox').selectOption('topic')
  await expect.poll(async () => Number(await map.getAttribute('data-edges'))).toBeLessThanOrEqual(10)
  await panel.getByRole('combobox').selectOption('all')

  // kind D: related documents of the selected page's document
  await expect.poll(async () => Number(await map.getAttribute('data-related'))).toBeGreaterThan(0)
  await expect(page.getByTestId('selection-card')).toContainText(/Related: \S+ · \d+ %/)

  // document focus: its pages (and its related documents' pages) keep their color
  await page.getByTestId('selection-card').getByRole('button', { name: 'Focus this document' }).click()
  await expect(page).toHaveURL(/[?&]doc=0a0b0c0d-1111-5222-8333-444455556666/)
  await expect.poll(async () => Number(await map.getAttribute('data-focus'))).toBeGreaterThanOrEqual(15)
  await expect(panel).toContainText('Document focus: ADB123456')
  await panel.getByRole('button', { name: 'Clear focus' }).click()
  await expect(map).toHaveAttribute('data-focus', '0')

  // switching a kind off removes its lines
  await panel.getByRole('checkbox', { name: 'Similar pages' }).click()
  await expect(map).toHaveAttribute('data-edges', '0')
  await expect(page).toHaveURL(/rel=/)
})

/** A screenshot of a page area once two shots 300 ms apart agree (the map has drawn). */
async function stableShot(page: Page, clip: { x: number; y: number; width: number; height: number }) {
  let last = await page.screenshot({ clip })
  for (let i = 0; i < 30; i++) {
    await page.waitForTimeout(300)
    const next = await page.screenshot({ clip })
    if (next.equals(last)) return next
    last = next
  }
  throw new Error('the map did not settle')
}

/** The page-type requests of a run: CMPT and CMPS shards. */
const pageTypeRequests = (requests: string[]) =>
  requests.filter((r) => r.startsWith('t0/pagetypes/') || r.startsWith('t0/pagescores/'))

test('page-type add-on: region names zoomed out, topic names zoomed in; no CMPT or CMPS at the first view', async ({
  page,
}) => {
  await mockApi(page)
  const requests = await mockMap(page)
  // when the names first show, the tiles of the first view have loaded (G2: names never delay tiles)
  await page.addInitScript(() => {
    const w = window as unknown as { __tilesAtNames?: number }
    new MutationObserver(() => {
      if (w.__tilesAtNames != null || !document.querySelector('[data-testid="map"][data-names="regions"]'))
        return
      w.__tilesAtNames = performance
        .getEntriesByType('resource')
        .filter((e) => /\/tiles\/.+\.bin$/.test(e.name)).length
    }).observe(document, { subtree: true, attributes: true, attributeFilter: ['data-names'] })
  })
  await page.goto('/?mx=0.5&my=0.5&mz=0')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-names', 'regions')
  expect(await page.evaluate(() => (window as { __tilesAtNames?: number }).__tilesAtNames)).toBeGreaterThan(0)
  // the names grow with the zoom (12 px at zoom 0)
  await expect(map).toHaveAttribute('data-name-size', '12.0')
  expect(Number(await map.getAttribute('data-name-count'))).toBeGreaterThan(0)
  await expect
    .poll(() => requests.filter((r) => r.startsWith('t0/tiles/') && r.endsWith('.bin')).length)
    .toBeGreaterThan(0)
  expect(requests).toContain('t0/names.json')
  // gate G2: the first view loads no page-type shard and no score shard
  expect(pageTypeRequests(requests)).toEqual([])

  await page.goto('/?mx=0.5&my=0.5&mz=1')
  await expect(map).toHaveAttribute('data-names', 'regions')
  await expect(map).toHaveAttribute('data-name-size', '20.0')
  // only names in the view are placed: center on topic 5 (0.60, 0.36)
  await page.goto('/?mx=0.6&my=0.36&mz=3')
  await expect(map).toHaveAttribute('data-generation', 't0')
  await expect(map).toHaveAttribute('data-names', 'topics')
  await expect(map).toHaveAttribute('data-name-size', '18.0')
  expect(Number(await map.getAttribute('data-name-count'))).toBeGreaterThan(0)

  // the Topics panel alone loads nothing; the "Page type" section loads all CMPT shards, no CMPS
  await page.getByRole('button', { name: 'Topics' }).click()
  await expect(page.getByTestId('topics-panel')).toBeVisible()
  expect(pageTypeRequests(requests)).toEqual([])
  await page.getByRole('button', { name: 'Page type' }).click()
  await expect
    .poll(() => [...new Set(pageTypeRequests(requests))].sort())
    .toEqual(['t0/pagetypes/0.bin', 't0/pagetypes/1.bin', 't0/pagetypes/2.bin'])
})

test('page-type filter (pt=): chips with counts, the other pages fade, with the topic filter, clear', async ({
  page,
}) => {
  await mockApi(page)
  const requests = await mockMap(page)
  const code = T0_NAMES.types.find((t) => t.code === 4)!
  const tables = T0_NAMES.types.find((t) => t.code === 5)!
  await page.goto('/?mx=0.5&my=0.5&mz=0&pt=4')
  const map = page.getByTestId('map')
  // the filter applies once the CMPT shards are loaded
  await expect(map).toHaveAttribute('data-page-filter', '4')
  // the right part of the map (the panel is at the top left): its pixels with the filter
  const box = (await map.boundingBox())!
  const left = Math.max(box.width * 0.6, 380)
  const clip = { x: box.x + left, y: box.y, width: box.width - left, height: box.height }
  await expect.poll(() => requests.filter((r) => r.startsWith('t0/tiles/0/')).length).toBeGreaterThan(0)
  const faded = await stableShot(page, clip)
  const section = page.getByTestId('page-type-section')
  await expect(section.getByRole('button', { name: /^code/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(section.getByRole('button', { name: /^code/ })).toContainText(String(code.pages))
  await expect(section.getByTestId('page-type-count')).toHaveText(`${code.pages} pages match`)
  expect(requests.filter((r) => r.startsWith('t0/pagescores/'))).toEqual([])

  // a second type: OR
  await section.getByRole('button', { name: /^tables/ }).click()
  await expect(page).toHaveURL(/pt=4%2C5/)
  await expect(map).toHaveAttribute('data-page-filter', '4,5')
  await expect(section.getByTestId('page-type-count')).toHaveText(`${code.pages + tables.pages} pages match`)

  // a flag: both groups must pass
  await section.getByRole('button', { name: 'bad text layer' }).click()
  await expect(map).toHaveAttribute('data-page-filter', '4,5,f15')
  const n = Number((await section.getByTestId('page-type-count').textContent())?.split(' ')[0])
  expect(n).toBeGreaterThan(0)
  expect(n).toBeLessThan(code.pages + tables.pages)

  // with the topic filter: the chosen topics stay, and the page-type filter stays
  await page.getByTestId('topics-panel').getByRole('searchbox').fill('radar')
  await expect(map).toHaveAttribute('data-emphasis', '1')
  await expect(map).toHaveAttribute('data-page-filter', '4,5,f15')

  // clear both filters: the dots return to the normal alpha, so the pixels change
  await page.getByTestId('topics-panel').getByRole('searchbox').fill('')
  await section.getByRole('button', { name: 'Clear' }).click()
  await expect(page).not.toHaveURL(/pt=/)
  await expect(map).toHaveAttribute('data-page-filter', '')
  await expect(map).toHaveAttribute('data-emphasis', '')
  const normal = await stableShot(page, clip)
  expect(normal.equals(faded)).toBe(false)
  // the same filter again gives the same faded pixels
  await section.getByRole('button', { name: /^code/ }).click()
  await expect(map).toHaveAttribute('data-page-filter', '4')
  await expect.poll(async () => (await page.screenshot({ clip })).equals(faded)).toBe(true)
})

test('page-type card: the selected page has its type and flags; Show scores gives 12 score bars; one CMPS shard', async ({
  page,
}) => {
  await mockApi(page)
  const requests = await mockMap(page)
  // page 489 of t0: code, with the flags tables and bad text layer (web/dev/make_t0_pagetype.py)
  await page.goto('/?mx=0.6&my=0.35&mz=3&sel=489_0.60000_0.35000_5')
  const card = page.getByTestId('selection-card')
  await expect(card).toContainText('ADB123456, page 1')
  await expect(card).toContainText('Page type: code · flags: tables, bad text layer')
  // the scores show on request (the table is tall); the choice stays for the next selection
  await expect(card.getByTestId('page-type-scores')).toHaveCount(0)
  await card.getByRole('button', { name: 'Show scores' }).click()
  const scores = card.getByTestId('page-type-scores')
  await expect(scores.getByRole('row')).toHaveCount(12)
  await expect(scores.getByRole('row', { name: /^code/ })).toContainText('0.91')
  await expect(scores.getByRole('row', { name: /^code/ })).toContainText('primary type')
  await expect(scores.getByRole('row', { name: /^bad text layer/ })).toContainText('flag')
  await expect(scores.getByRole('row', { name: /^subject text/ })).toContainText('0.16')
  // the card loads one CMPT shard and one CMPS shard (by pages_per_shard of relations.json)
  expect([...new Set(pageTypeRequests(requests))].sort()).toEqual([
    't0/pagescores/3.bin',
    't0/pagetypes/1.bin',
  ])
  await card.getByRole('button', { name: 'Hide scores' }).click()
  await expect(card.getByTestId('page-type-scores')).toHaveCount(0)
})

test('topic links (kind 3) show only when the map is zoomed out', async ({ page }) => {
  await mockApi(page)
  const tg = JSON.parse(fixture('map/t0/topic_graph.json').toString()) as { links: unknown[] }
  await page.goto('/?mx=0.5&my=0.5&mz=0&rel=sim,doc,reldoc,topic')
  const map = page.getByTestId('map')
  await expect(map).toHaveAttribute('data-topic-links', String(tg.links.length))
  await page.goto('/?mx=0.5&my=0.5&mz=3&rel=sim,doc,reldoc,topic')
  await expect(map).toHaveAttribute('data-generation', 't0')
  await expect(map).toHaveAttribute('data-topic-links', '0')
})

test('identical pages (CMDU): the card counts them; "Show identical pages" links them', async ({ page }) => {
  const { DupGroups, DocPathShard } = await import('../src/map/m7formats')
  const buf = (name: string) => {
    const b = fixture(`map/t0/${name}`)
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
  }
  // the first duplicate group of t0 (3 pages of one document) and the position of its first page
  const groups = DupGroups.parse(buf('dup_groups.bin'))
  const { readdirSync } = await import('node:fs')
  const dir = new URL('./fixtures/map/t0/docpaths/', import.meta.url)
  let target: { pageIndex: number; x: number; y: number; topic: number; members: number[] } | null = null
  for (const f of readdirSync(dir)) {
    const shard = DocPathShard.parse(buf(`docpaths/${f}`))
    for (const id of shard.docIds())
      for (const p of shard.pathOf(id) ?? []) {
        const m = groups.membersOf(p.pageIndex)
        if (!target && m.length === 3) target = { ...p, members: m }
      }
  }
  expect(target).not.toBeNull()
  const t = target!
  await mockApi(page)
  await page.goto(
    `/?mx=${t.x}&my=${t.y}&mz=3&sel=${t.pageIndex}_${t.x.toFixed(5)}_${t.y.toFixed(5)}_${t.topic}`,
  )
  const card = page.getByTestId('selection-card')
  await expect(card).toContainText('2 identical pages elsewhere')
  await card.getByRole('button', { name: 'Show identical pages' }).click()
  await expect(page.getByTestId('map')).toHaveAttribute('data-dup-links', '2')
  await expect(page).toHaveURL(/dups=1/)
})

test('a generation without relations.json: the panel says so and offers nothing', async ({ page }) => {
  await mockApi(page)
  await page.route('**/map/t0/relations.json', (r) => r.fulfill({ status: 404 }))
  await page.goto('/?mx=0.6&my=0.35&mz=3&sel=489_0.60000_0.35000_5')
  await page.getByRole('button', { name: 'Relations' }).click()
  await expect(page.getByTestId('relations-panel')).toContainText('This map has no relations yet.')
  await expect(page.getByTestId('map')).toHaveAttribute('data-edges', '0')
})

// ---- P5 step 5d: the live broker (202 jobs, broker errors, health, depth, images, sign-in) ----

const JOB = '0193f6a2-7b5c-7d3e-9f10-00000000a001'

/** A broker that answers a search with 202 and then the job views in `views`, in order. */
async function mockJob(page: Page, views: string[], route = '**/api/search') {
  const polls: string[] = []
  await page.route(route, (r) =>
    r.fulfill({
      status: 202,
      contentType: 'application/json',
      headers: { 'Retry-After': '1' },
      body: fixture('job-accepted.json'),
    }),
  )
  await page.route('**/api/jobs/*', (r) => {
    polls.push(new URL(r.request().url()).pathname)
    const v = views.length > 1 ? views.shift()! : views[0]!
    return r.fulfill({ status: 200, contentType: 'application/json', body: fixture(v) })
  })
  return polls
}

test('202: the browser polls the job (queued, running, done) and shows the results', async ({ page }) => {
  await mockApi(page)
  const polls = await mockJob(page, ['job-queued.json', 'job-running.json', 'job-search-done.json'])
  await page.goto('/?q=radar')
  await expect(page.getByText('Waiting in the queue…')).toBeVisible()
  await expect(page.getByRole('listitem')).toHaveCount(3)
  expect(polls).toEqual([`/api/jobs/${JOB}`, `/api/jobs/${JOB}`, `/api/jobs/${JOB}`])
})

test('a new query stops the polls of the old job', async ({ page }) => {
  await mockApi(page)
  const polls = await mockJob(page, ['job-running.json'])
  await page.goto('/?q=radar')
  await expect.poll(() => polls.length).toBeGreaterThan(0)
  await page.unroute('**/api/search')
  await page.route('**/api/search', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: fixture('search.json') }),
  )
  await page.getByRole('searchbox').fill('infrared')
  await page.getByRole('button', { name: 'Search' }).click()
  await expect(page.getByRole('listitem')).toHaveCount(3)
  const n = polls.length
  await page.waitForTimeout(2500)
  expect(polls.length).toBe(n)
})

test('a job that fails shows its message', async ({ page }) => {
  await mockApi(page)
  await mockJob(page, ['job-error.json'])
  await page.goto('/?q=radar')
  await expect(
    page.getByText('A part of the search service is not available. Try again later.'),
  ).toBeVisible()
})

test('broker errors: quota with the limit and the reset time, offline with the map, a 401', async ({
  page,
}) => {
  await mockApi(page, { search: [429, 'error-quota.json'] })
  await page.goto('/?q=radar')
  await expect(
    page.getByText(/^You used your 250 searches for today\. The limit resets at .+\.$/),
  ).toBeVisible()

  await page.unroute('**/api/search')
  await page.route('**/api/search', (r) =>
    r.fulfill({ status: 503, contentType: 'application/json', body: fixture('error-home-offline.json') }),
  )
  await page.goto('/?q=offline')
  await expect(page.getByText('Search is offline right now. The map still works.')).toBeVisible()
  await expect(page.getByTestId('map')).toHaveAttribute('data-generation', 't0')
})

test('the status line: tier, searches used, the reset time; offline', async ({ page }) => {
  await mockApi(page, { health: 'health-online.json' })
  await page.goto('/')
  await expect(page.getByTestId('status-line')).toHaveText(
    /^Not signed in · 3 of 250 searches today · resets at .+$/,
  )
  await expect(page.getByText('All searches are logged and kept with no fixed deletion date.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Terms of use' })).toHaveAttribute('href', '/terms')

  await page.unroute('**/api/health')
  await page.route('**/api/health', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: fixture('health-offline.json') }),
  )
  await page.reload()
  await expect(page.getByTestId('status-line')).toHaveText(
    'Search is offline right now. The map still works.',
  )
})

test('overlay 202: the highlight comes from the polled job', async ({ page }) => {
  await mockApi(page)
  await mockJob(page, ['job-running.json', 'job-overlay-done.json'], '**/api/overlay/**')
  await page.goto(`/page/${DOC}/4?rid=${search.request_id}`)
  await expect(page.getByRole('slider', { name: 'Highlight' })).toBeVisible()
})

test('depth (P5 5b): 5 to 100; k=100 sends top_k 100; k=30 falls back to 25', async ({ page }) => {
  const bodies = await mockApi(page)
  await page.goto('/')
  const depth = page.getByRole('combobox', { name: 'Results' })
  await expect(depth.locator('option')).toHaveText(['5', '10', '25', '50', '100'])
  await page.getByRole('searchbox').fill('radar')
  await depth.selectOption('100')
  await page.getByRole('button', { name: 'Search' }).click()
  await expect(page).toHaveURL(/[?&]k=100/)
  await expect
    .poll(() => bodies.at(-1))
    .toEqual({ query: 'radar', mode: 'auto', top_k: 100, terms: 'terms-v1' })
  await page.goto('/?q=radar&k=30')
  await expect(depth).toHaveValue('25')
  // search.json: 3 hits, visual depth 6: no note
  await expect(page.locator('ol li[data-rank]').first()).toBeVisible()
  await expect(page.getByTestId('visual-depth')).toHaveCount(0)
})

test('a page image that fails shows the reason and a Retry button, not a broken image', async ({ page }) => {
  await mockApi(page)
  let refuse = true
  await page.unroute('**/api/page/**')
  await page.route('**/api/page/**', (r) =>
    refuse
      ? r.fulfill({ status: 429, contentType: 'application/json', body: fixture('error-quota.json') })
      : r.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') }),
  )
  await page.goto('/?q=radar')
  const failed = page.getByTestId('image-failed').first()
  await expect(failed).toContainText('Daily page limit used')
  await expect(failed).toHaveAttribute('title', /You used your 250 page views for today/)
  // the starts are paced (about 500 ms apart): wait until all three thumbnails were refused
  await expect(page.getByTestId('image-failed')).toHaveCount(3)
  refuse = false
  await failed.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByTestId('image-failed')).toHaveCount(2) // the other two still wait for their own Retry
  await expect(page.locator('[data-rank="1"] img')).toBeVisible()
})

// ---- the mocked Cognito (issuer discovery, authorize, token, revoke, logout) ----

const ISSUER = 'https://cognito-idp.us-east-1.amazonaws.com/us-east-1_E2Etest'
const LOGIN = 'https://auth.dtic.vampirevampirevampire.com'
const CORS = { 'Access-Control-Allow-Origin': '*' }
const b64 = (o: object) => Buffer.from(JSON.stringify(o)).toString('base64url')
const jwt = (claims: object) => `${b64({ alg: 'RS256', kid: 'e2e' })}.${b64(claims)}.c2lnbmF0dXJl`

async function mockCognito(page: Page) {
  const now = Math.floor(Date.now() / 1000)
  const access = jwt({
    iss: ISSUER,
    token_use: 'access',
    client_id: 'e2e-client',
    sub: 'u1',
    exp: now + 900,
    iat: now,
  })
  await page.route(`${ISSUER}/.well-known/openid-configuration`, (r) =>
    r.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: CORS,
      body: JSON.stringify({
        issuer: ISSUER,
        authorization_endpoint: `${LOGIN}/oauth2/authorize`,
        token_endpoint: `${LOGIN}/oauth2/token`,
        end_session_endpoint: `${LOGIN}/logout`,
        revocation_endpoint: `${LOGIN}/oauth2/revoke`,
        jwks_uri: `${ISSUER}/.well-known/jwks.json`,
        code_challenge_methods_supported: ['S256'],
      }),
    }),
  )
  const authorize: URL[] = []
  await page.route(`${LOGIN}/oauth2/authorize?*`, (r) => {
    const u = new URL(r.request().url())
    authorize.push(u)
    const back = new URL(u.searchParams.get('redirect_uri')!)
    back.searchParams.set('code', 'e2e-code')
    back.searchParams.set('state', u.searchParams.get('state')!)
    return r.fulfill({ status: 302, headers: { Location: back.toString() } })
  })
  await page.route(`${LOGIN}/oauth2/token`, (r) =>
    r.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: CORS,
      body: JSON.stringify({
        access_token: access,
        id_token: jwt({
          iss: ISSUER,
          aud: 'e2e-client',
          sub: 'u1',
          email: 'member@example.test',
          exp: now + 900,
          iat: now,
        }),
        refresh_token: 'e2e-refresh',
        token_type: 'Bearer',
        expires_in: 900,
      }),
    }),
  )
  const revoked: string[] = []
  await page.route(`${LOGIN}/oauth2/revoke`, (r) => {
    revoked.push(r.request().postData() ?? '')
    return r.fulfill({ status: 200, headers: CORS, body: '' })
  })
  await page.route(`${LOGIN}/logout?*`, (r) => {
    const u = new URL(r.request().url())
    return r.fulfill({ status: 302, headers: { Location: u.searchParams.get('logout_uri')! } })
  })
  return { access, authorize, revoked }
}

test('sign-in: code + PKCE, back on the same search, the access token on /api/*, sign-out', async ({
  page,
}) => {
  await mockApi(page, { health: 'health-online.json' })
  const auth = await mockCognito(page)
  const sent: (string | null)[] = []
  page.on('request', (r) => {
    if (new URL(r.url()).pathname === '/api/search') sent.push(r.headers()['authorization'] ?? null)
  })
  await page.goto('/?q=radar')
  await expect(page.getByRole('listitem')).toHaveCount(3)
  expect(sent).toEqual([null])

  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await expect(page.getByText('member@example.test')).toBeVisible()
  // back on the search that was open, without the code and state (the map may add its view)
  await expect(page).toHaveURL(/\/\?q=radar(&m[xyz]=[-0-9.]+)*$/)
  const a = auth.authorize[0]!
  expect(a.searchParams.get('response_type')).toBe('code')
  expect(a.searchParams.get('code_challenge_method')).toBe('S256')
  expect(a.searchParams.get('client_id')).toBe('e2e-client')

  await page.getByRole('searchbox').fill('infrared')
  await page.getByRole('button', { name: 'Search' }).click()
  await expect.poll(() => sent.at(-1)).toBe(`Bearer ${auth.access}`)
  // the token is in this tab's sessionStorage only
  expect(await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('oidc')))).toEqual([])

  // the broker refuses the token: expired, never a silent anonymous retry
  await page.unroute('**/api/search')
  await page.route('**/api/search', (r) =>
    r.fulfill({ status: 401, contentType: 'application/json', body: fixture('error-unauthorized.json') }),
  )
  await page.getByRole('searchbox').fill('expired')
  await page.getByRole('button', { name: 'Search' }).click()
  await expect(page.getByText('Your sign-in has expired. Sign in again.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in again' })).toBeVisible()

  await page.getByRole('button', { name: 'Sign out' }).click()
  // through Cognito's /logout and back: signed out, the stored user gone
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in again' })).toHaveCount(0)
  expect(auth.revoked.some((b) => b.includes('token=e2e-refresh'))).toBe(true)
  expect(
    await page.evaluate(() => Object.keys(sessionStorage).filter((k) => k.startsWith('oidc.user'))),
  ).toEqual([])
})

// ---- the account's Lambda limit (release check of web-v0.3.0): page-request slots, gateway 429 ----

test('a depth-100 grid: page requests start about 500 ms apart, at most 6 in flight, and all load', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await mockApi(page, { search: [200, 'search-100.json'] })
  let inFlight = 0
  let most = 0
  let served = 0
  const starts: number[] = []
  await page.route('**/api/page/**', async (route) => {
    // the <img> shows the fetched image (live: the /pages/ copy from the browser cache); only
    // the fetch is the broker request that the limit is for
    if (route.request().resourceType() !== 'fetch')
      return route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
    starts.push(Date.now())
    inFlight++
    most = Math.max(most, inFlight)
    await new Promise((r) => setTimeout(r, 2500)) // a slow page copy: several overlap
    served++
    inFlight--
    await route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/?q=infrared&view=grid')
  await expect(page.locator('[role="listitem"][data-rank]').first()).toBeVisible()
  // the first cards: every mounted thumbnail ends up loaded, none waits for ever
  await expect.poll(() => page.getByTestId('image-waiting').count(), { timeout: 60_000 }).toBe(0)
  const first = served
  expect(first).toBeGreaterThan(6)
  // scroll to the end: the new cards queue up too
  await expect(async () => {
    await page.mouse.wheel(0, 4000)
    await expect(page.locator('[data-rank="100"]')).toBeVisible({ timeout: 500 })
  }).toPass({ timeout: 15_000 })
  await expect.poll(() => page.getByTestId('image-waiting').count(), { timeout: 60_000 }).toBe(0)
  expect(served).toBeGreaterThan(first)
  expect(most).toBeLessThanOrEqual(6)
  expect(most).toBeGreaterThan(1) // slow copies overlap: the pacing does not serialize them
  const gaps = starts.slice(1).map((t, i) => t - (starts[i] as number))
  // The client grants starts 500 ms apart; a request can reach the mock a little later than its
  // grant when the page thread is busy (CI), so one gap can look shorter: the median holds the rule.
  const sorted = [...gaps].sort((x, y) => x - y)
  expect(sorted[Math.floor(sorted.length / 2)]).toBeGreaterThanOrEqual(480)
  expect(sorted[0]).toBeGreaterThanOrEqual(350)
  await expect(page.getByTestId('image-failed')).toHaveCount(0)
})

test("API Gateway's 429 (no error code): the search and the page images are retried, not 'limit used'", async ({
  page,
}) => {
  const bodies = await mockApi(page)
  const gw = { status: 429, contentType: 'application/json', body: '{"message":"Too Many Requests"}' }
  let searches = 0
  await page.route('**/api/search', async (route) => {
    bodies.push(route.request().postDataJSON())
    searches++
    if (searches === 1) return route.fulfill(gw)
    await route.fulfill({ status: 200, contentType: 'application/json', body: fixture('search.json') })
  })
  const tries = new Map<string, number>()
  await page.route('**/api/page/**', async (route) => {
    const url = route.request().url()
    const n = (tries.get(url) ?? 0) + 1
    tries.set(url, n)
    if (route.request().resourceType() === 'fetch' && n <= 2) return route.fulfill(gw) // two throttled tries
    await route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
  })
  await page.goto('/?q=infrared')
  await expect(page.locator('ol li[data-rank]').first()).toBeVisible({ timeout: 10_000 })
  expect(searches).toBe(2)
  await expect(page.getByText(/You used your/)).toHaveCount(0)
  const thumb = page.getByRole('listitem').first().locator('img')
  await expect
    .poll(() => thumb.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth), { timeout: 10_000 })
    .toBe(120)
  await expect(page.getByTestId('image-failed')).toHaveCount(0)
})

/** A token bucket like API Gateway's route throttle: `rate` requests/s, `burst` at once. */
function bucket(rate: number, burst = 1) {
  let tokens = burst
  let last = Date.now()
  return () => {
    const now = Date.now()
    tokens = Math.min(burst, tokens + ((now - last) / 1000) * rate)
    last = now
    if (tokens < 1) return false
    tokens -= 1
    return true
  }
}

test('site-wide route limits (search 0.1/s, page 1/s, health 0.2/s): retried, no fault shown', async ({
  page,
}) => {
  test.setTimeout(60_000)
  await mockApi(page)
  const gw = { status: 429, contentType: 'application/json', body: '{"message":"Too Many Requests"}' }
  const [searchOk, pageOk, healthOk] = [bucket(0.1), bucket(1), bucket(0.2)]
  const searches: number[] = []
  let healthRefused = 0
  let refuseHealth = false
  await page.route('**/api/health', (route) => {
    if (!refuseHealth && healthOk())
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: fixture('health-online.json'),
      })
    healthRefused++
    return route.fulfill(gw)
  })
  await page.route('**/api/search', (route) => {
    const ok = searchOk()
    searches.push(ok ? 200 : 429)
    return ok
      ? route.fulfill({ status: 200, contentType: 'application/json', body: fixture('search.json') })
      : route.fulfill(gw)
  })
  await page.route('**/api/page/**', (route) =>
    route.request().resourceType() !== 'fetch' || pageOk()
      ? route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
      : route.fulfill(gw),
  )

  await page.goto('/?q=infrared')
  await expect(page.locator('ol li[data-rank]').first()).toBeVisible()
  await expect(page.getByTestId('status-line')).toBeVisible()
  // 3 thumbnails at 1 page request/s: all load, no placeholder
  await expect.poll(() => page.getByTestId('image-waiting').count(), { timeout: 20_000 }).toBe(0)
  await expect(page.getByTestId('image-failed')).toHaveCount(0)

  // a second search inside the 10 s window: refused, retried after the window, then shown;
  // the health refetch after it meets the limit (refused from now on)
  refuseHealth = true
  await page.getByRole('searchbox').fill('radar')
  await page.getByRole('button', { name: 'Search' }).click()
  await expect(page).toHaveURL(/q=radar/)
  await expect.poll(() => searches.length).toBeGreaterThanOrEqual(2)
  await expect.poll(() => searches.at(-1), { timeout: 20_000 }).toBe(200)
  expect(searches[0]).toBe(200)
  expect(searches.slice(1, -1)).toContain(429)
  await expect(page.locator('ol li[data-rank]').first()).toBeVisible()
  await expect(page.getByText(/went wrong|failed/i)).toHaveCount(0)
  // the status line keeps its last value
  await expect.poll(() => healthRefused, { timeout: 10_000 }).toBeGreaterThan(0)
  await expect(page.getByTestId('status-line')).toBeVisible()
})

test.describe('search terms gate (plan search-terms-v1 §4)', () => {
  test('a ?q= link waits for Accept: no search before it, the map works; Accept sends the version', async ({
    page,
  }) => {
    const bodies = await mockApi(page)
    await page.goto('/?q=infrared')
    const gate = page.getByRole('region', { name: 'Search terms' })
    await expect(gate).toBeVisible()
    await expect(page.getByRole('searchbox', { name: 'Search the archive' })).toHaveCount(0)
    await expect(page.getByTestId('map')).toBeVisible() // the map is not a search
    await page.waitForTimeout(500)
    expect(bodies).toEqual([])

    await gate.getByRole('button', { name: 'Accept' }).click()
    await expect(page.getByRole('listitem')).toHaveCount(3)
    expect(bodies).toEqual([{ query: 'infrared', mode: 'auto', top_k: 5, terms: 'terms-v1' }])
    await expect(page.getByRole('searchbox', { name: 'Search the archive' })).toBeFocused()
    await expect(gate).toHaveCount(0)

    // kept in this browser: a reload shows no gate
    await page.reload()
    await expect(page.getByRole('searchbox', { name: 'Search the archive' })).toBeVisible()
    await expect(page.getByRole('region', { name: 'Search terms' })).toHaveCount(0)
  })

  test('keyboard: Tab reaches Accept and the link; Enter accepts', async ({ page }) => {
    await mockApi(page)
    await page.goto('/')
    const accept = page.getByRole('button', { name: 'Accept' })
    await expect(accept).toBeVisible()
    for (let i = 0; i < 20 && !(await accept.evaluate((b) => b === document.activeElement)); i++)
      await page.keyboard.press('Tab')
    await expect(accept).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(page.getByRole('link', { name: 'Read the full terms' })).toBeFocused()
    await page.keyboard.press('Shift+Tab')
    await page.keyboard.press('Enter')
    await expect(page.getByRole('searchbox', { name: 'Search the archive' })).toBeFocused()
  })

  test('the full terms at /terms, and back', async ({ page }) => {
    await mockApi(page)
    await page.goto('/')
    await page.getByRole('link', { name: 'Read the full terms' }).click()
    await expect(page).toHaveURL(/\/terms$/)
    await expect(page.getByRole('heading', { name: 'Terms of use: search logging' })).toBeVisible()
    await expect(page.getByText('Version terms-v1')).toBeVisible()
    await expect(page.getByText(/with no fixed deletion\s+date/)).toBeVisible()
    await page.getByRole('link', { name: 'Back to search' }).click()
    await expect(page.getByRole('region', { name: 'Search terms' })).toBeVisible()
  })

  test('an older stored version shows the gate', async ({ page }) => {
    await mockApi(page)
    await page.addInitScript(() => localStorage.setItem('pdf-rag.terms', 'terms-v0'))
    await page.goto('/')
    await expect(page.getByRole('region', { name: 'Search terms' })).toBeVisible()
  })

  test('403 terms_required: the gate again; Accept sends the search again', async ({ page }) => {
    const bodies = await mockApi(page)
    await page.addInitScript(() => {
      if (!sessionStorage.getItem('seeded')) {
        localStorage.setItem('pdf-rag.terms', 'terms-v1')
        sessionStorage.setItem('seeded', '1')
      }
    })
    let n = 0
    await page.route('**/api/search', async (route) => {
      bodies.push(route.request().postDataJSON())
      if (n++ === 0)
        return route.fulfill({
          status: 403,
          contentType: 'application/json',
          body: JSON.stringify({
            error: { code: 'terms_required', message: 'Accept the search terms first.' },
          }),
        })
      await route.fulfill({ status: 200, contentType: 'application/json', body: fixture('search.json') })
    })
    await page.goto('/?q=infrared')
    const gate = page.getByRole('region', { name: 'Search terms' })
    await expect(gate).toBeVisible()
    expect(await page.evaluate(() => localStorage.getItem('pdf-rag.terms'))).toBeNull()
    await gate.getByRole('button', { name: 'Accept' }).click()
    await expect(page.getByRole('listitem')).toHaveCount(3)
    expect(bodies).toHaveLength(2)
  })
})

// ---- cached page copies straight from /pages/ (plan page-direct-v1) ----

test('cached copies load from /pages/ with no broker call and no pacing; a missing copy uses /api/page once', async ({
  page,
}) => {
  await mockApi(page, { search: [200, 'search-100.json'] })
  const broker: string[] = []
  await page.route('**/api/page/**', async (route) => {
    if (route.request().resourceType() === 'fetch') broker.push(new URL(route.request().url()).pathname)
    await route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') })
  })
  // every copy exists except page 4 of the first document
  const missing = /\/pages\/6f1c0c3e-1111-5222-8333-444455556666\/4\//
  await page.route(PAGE_COPY, (route) =>
    missing.test(route.request().url())
      ? route.fulfill({ status: 403, contentType: 'application/xml', body: '<Error/>' })
      : route.fulfill({ status: 200, contentType: 'image/png', body: fixture('page.png') }),
  )
  await page.setViewportSize({ width: 1280, height: 800 })
  const t0 = Date.now()
  await page.goto('/?q=infrared&view=grid')
  await expect(page.locator('[role="listitem"][data-rank]').first()).toBeVisible()
  await expect.poll(() => page.getByTestId('image-waiting').count(), { timeout: 20_000 }).toBe(0)
  const loaded = await page.locator('[role="listitem"][data-rank] img').count()
  expect(loaded).toBeGreaterThan(6)
  // no 500 ms pacing for copies: the first screen loads well under loaded × 500 ms
  expect(Date.now() - t0).toBeLessThan(loaded * 500)
  expect(broker.every((p) => p.startsWith('/api/page/6f1c0c3e-1111-5222-8333-444455556666/4'))).toBe(true)
  expect(broker.length).toBeLessThanOrEqual(1)
  await expect(page.getByTestId('image-failed')).toHaveCount(0)
})

// ---- 429 rate_limited from the WAF rate rules (plan waf-rate-limit-v1) ----

test('429 rate_limited: the text with the time, no retry, no /api/ request until Retry-After', async ({
  page,
}) => {
  await mockApi(page, { health: 'health-online.json' })
  const api: { path: string; t: number }[] = []
  page.on('request', (r) => {
    const u = new URL(r.url())
    if (u.pathname.startsWith('/api/')) api.push({ path: u.pathname, t: Date.now() })
  })
  let n = 0
  await page.route('**/api/search', async (route) => {
    if (n++ === 0)
      return route.fulfill({
        status: 429,
        contentType: 'application/json',
        headers: { 'Retry-After': '3' },
        body: fixture('error-rate-limited.json'),
      })
    await route.fulfill({ status: 200, contentType: 'application/json', body: fixture('search.json') })
  })
  await page.goto('/?q=radar')
  await expect(
    page.getByText('You sent many requests in a short time. Try again in about 3 s.'),
  ).toBeVisible()
  const blockedAt = Date.now()
  // a new search inside the pause sends nothing
  await page.getByRole('searchbox', { name: 'Search the archive' }).fill('infrared')
  await page.keyboard.press('Enter')
  await expect(
    page.getByText(/You sent many requests in a short time\. Try again in about [1-3] s\./),
  ).toBeVisible()
  await page.waitForTimeout(2000)
  expect(api.filter((r) => r.t > blockedAt)).toEqual([])
  expect(n).toBe(1) // no automatic retry
  // after Retry-After the same search goes out again
  await page.waitForTimeout(1500)
  await page.getByRole('searchbox', { name: 'Search the archive' }).fill('radar')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('listitem')).toHaveCount(3)
  expect(n).toBe(2)
})

test.describe('owner view', () => {
  test('the production build has no owner route and asks for no owner data', async ({ page }) => {
    const owner: string[] = []
    page.on('request', (r) => {
      if (new URL(r.url()).pathname.startsWith('/owner-data')) owner.push(r.url())
    })
    await page.goto('/owner')
    await expect(page.getByText('Page not found.')).toBeVisible()
    expect(owner).toEqual([])
  })
})

// ---- saved list (plan saved-list-v1) ------------------------------------------------------------

const DOC2 = '0a0b0c0d-1111-5222-8333-444455556666'
/** The Save toggles: "Save" / "Save page", and "Saved" (aria-pressed) once saved. */
const SAVE = { name: /^(Save|Saved)$/ }
const SAVE_PAGE = { name: /^(Save page|Saved)$/ }

test.describe('saved list', () => {
  test('save from a result and the page view; a saved page opens with no search and no overlay', async ({
    page,
  }) => {
    await mockApi(page)
    await page.goto('/?q=infrared')
    const rows = page.locator('ol li[data-rank]')
    await expect(rows).toHaveCount(3)
    const header = page.getByRole('banner')
    await expect(header.getByRole('link', { name: 'Saved', exact: true })).toBeVisible()

    // the result row: a toggle with a fixed name
    const save1 = rows.nth(0).getByRole('button', SAVE)
    await expect(save1).toHaveAttribute('aria-pressed', 'false')
    await save1.click()
    await expect(save1).toHaveAttribute('aria-pressed', 'true')
    await expect(save1).toHaveText('Saved')
    await expect(header.getByRole('link', { name: 'Saved (1)' })).toBeVisible()

    // the page view of hit 2: Save page
    await rows.nth(1).getByRole('link', { name: 'Infrared focal plane arrays' }).click()
    await expect(page).toHaveURL(new RegExp(`/page/${DOC2}/1\\?`))
    const savePage = page.getByRole('button', SAVE_PAGE)
    await savePage.click()
    await expect(savePage).toHaveAttribute('aria-pressed', 'true')
    await expect(header.getByRole('link', { name: 'Saved (2)' })).toBeVisible()

    // /saved: grouped by document
    await header.getByRole('link', { name: 'Saved (2)' }).click()
    await expect(page).toHaveURL(/\/saved$/)
    await expect(page.getByRole('heading', { name: 'Saved pages' })).toBeVisible()
    await expect(page.getByText('2 pages in 2 documents')).toBeVisible()
    const doc2 = page.getByRole('region', { name: 'Infrared focal plane arrays' })
    await expect(doc2.getByRole('heading')).toHaveText('ADB123456 Infrared focal plane arrays')
    await expect(doc2.getByText('Search: infrared')).toBeVisible()
    // the page view recorded the view
    await expect(page.getByTestId('recent-row')).toHaveText(['Infrared focal plane arrays, page 1Saved'])

    // a note
    await doc2.getByRole('button', { name: 'Add note' }).click()
    await doc2.getByRole('textbox', { name: 'Note for page 1' }).fill('see figure 3')
    await doc2.getByRole('button', { name: 'Save note' }).click()
    await expect(doc2.getByText('see figure 3')).toBeVisible()

    // open a saved page: one image, no search, no overlay
    const api: string[] = []
    page.on('request', (r) => {
      const u = new URL(r.url())
      if (u.pathname.startsWith('/api/')) api.push(u.pathname)
    })
    await page.getByRole('region', { name: 'ADA459530' }).getByRole('link', { name: 'Page 4' }).click()
    await expect(page).toHaveURL(new RegExp(`/page/${DOC}/4$`))
    await expect(page.getByRole('img', { name: 'Page 4' })).toBeVisible()
    await expect(page.getByRole('button', SAVE_PAGE)).toHaveAttribute('aria-pressed', 'true')
    expect(api.filter((p) => p === '/api/search' || p.startsWith('/api/overlay'))).toEqual([])

    // Remove on /saved, and the toggle in the results follows
    await page.goBack()
    await page.getByRole('button', { name: 'Remove page 4' }).click()
    await expect(page.getByText('1 page in 1 document')).toBeVisible()
    await page.goto('/?q=infrared')
    await expect(rows.nth(0).getByRole('button', SAVE)).toHaveAttribute('aria-pressed', 'false')
    await expect(rows.nth(1).getByRole('button', SAVE)).toHaveAttribute('aria-pressed', 'true')
  })

  test('save from a grid card and from the map card (accession from the map)', async ({ page }) => {
    await mockApi(page)
    await page.goto('/?q=infrared&view=grid')
    const card = page.locator('[role="listitem"][data-rank="3"]')
    await card.getByRole('button', SAVE).click()
    await expect(card.getByRole('button', SAVE)).toHaveAttribute('aria-pressed', 'true')

    // a map dot with no search: the card knows the page, docs.bin the accession
    await page.goto('/?mx=0.6&my=0.35&mz=3')
    const map = page.getByTestId('map')
    await expect(map).toHaveAttribute('data-generation', 't0')
    const p = await screenPoint(map, 0.6, 0.35)
    const sel = page.getByTestId('selection-card')
    await expect(async () => {
      await page.mouse.move(p.x - 1, p.y)
      await page.mouse.click(p.x, p.y)
      await expect(sel).toContainText('ADB123456, page 1', { timeout: 500 })
    }).toPass({ timeout: 15_000 })
    const mapSave = sel.getByRole('button', SAVE_PAGE)
    await mapSave.click()
    await expect(mapSave).toHaveAttribute('aria-pressed', 'true')

    await page.getByRole('banner').getByRole('link', { name: 'Saved (2)' }).click()
    await expect(
      page.getByRole('region', { name: 'ADB123456' }).getByRole('link', { name: 'Page 1' }),
    ).toBeVisible()
    await expect(
      page.getByRole('region', { name: 'Untitled document' }).getByRole('link', { name: 'Page 7' }),
    ).toBeVisible()
  })

  test('export CSV and JSON; the JSON imports into an empty list', async ({ page }) => {
    await mockApi(page)
    await page.addInitScript(
      ([doc, doc2]) => {
        if (sessionStorage.getItem('seeded')) return
        sessionStorage.setItem('seeded', '1')
        const t = '2026-12-17T10:00:00.000Z'
        const it = (
          doc_id: string,
          page: number,
          accession: string,
          title: string | null,
          note: string | null,
        ) => ({
          kind: 'page',
          doc_id,
          page,
          accession,
          title,
          query: 'infrared',
          note,
          saved_at: t,
          changed_at: t,
        })
        localStorage.setItem(
          'pdf-rag.saved',
          JSON.stringify({
            v: 1,
            saved: [
              it(doc!, 4, 'ADA459530', null, 'cooled, 77 K'),
              it(doc2!, 1, 'ADB123456', 'Infrared focal plane arrays', null),
            ],
            recent: [],
          }),
        )
      },
      [DOC, DOC2],
    )
    await page.goto('/saved')
    await expect(page.getByText('2 pages in 2 documents')).toBeVisible()
    const exportGroup = page.getByRole('group', { name: 'Export' })

    const [csv] = await Promise.all([
      page.waitForEvent('download'),
      exportGroup.getByRole('button', { name: 'CSV' }).click(),
    ])
    expect(csv.suggestedFilename()).toMatch(/^saved-pages-\d{4}-\d{2}-\d{2}\.csv$/)
    const origin = new URL(page.url()).origin
    const lines = readFileSync(await csv.path())
      .toString()
      .split('\r\n')
    expect(lines[0]).toBe('accession,title,page,link,query,note,saved_at')
    expect(lines).toContain(
      `ADA459530,,4,${origin}/page/${DOC}/4,infrared,"cooled, 77 K",2026-12-17T10:00:00.000Z`,
    )

    const [json] = await Promise.all([
      page.waitForEvent('download'),
      exportGroup.getByRole('button', { name: 'JSON' }).click(),
    ])
    const jsonPath = await json.path()

    // an empty list (another browser), then the import
    await page.evaluate(() => localStorage.removeItem('pdf-rag.saved'))
    await page.reload()
    await expect(page.getByText('No saved pages.')).toBeVisible()
    await page.getByTestId('saved-import').setInputFiles({
      name: 'list.json',
      mimeType: 'application/json',
      buffer: readFileSync(jsonPath),
    })
    await expect(page.getByRole('status')).toHaveText('2 pages added.')
    await expect(page.getByText('2 pages in 2 documents')).toBeVisible()

    // the same file again changes nothing; a file that is not an export is refused
    await page
      .getByTestId('saved-import')
      .setInputFiles({ name: 'list.json', mimeType: 'application/json', buffer: readFileSync(jsonPath) })
    await expect(page.getByRole('status')).toHaveText('No new pages in this file.')
    await page
      .getByTestId('saved-import')
      .setInputFiles({ name: 'x.json', mimeType: 'application/json', buffer: Buffer.from('[1]') })
    await expect(page.getByRole('status')).toHaveText('This file is not a saved-list export (JSON).')

    // Remove all asks first
    page.once('dialog', (d) => void d.accept())
    await page.getByRole('button', { name: 'Remove all' }).click()
    await expect(page.getByText('No saved pages.')).toBeVisible()
  })

  test('a browser that refuses the write keeps the list for the tab and says so', async ({ page }) => {
    await mockApi(page)
    await page.addInitScript(() => {
      const set = Storage.prototype.setItem
      Storage.prototype.setItem = function (k: string, v: string) {
        if (k === 'pdf-rag.saved') throw new DOMException('full', 'QuotaExceededError')
        return set.call(this, k, v)
      }
    })
    await page.goto('/?q=infrared')
    await page.locator('ol li[data-rank="1"]').getByRole('button', SAVE).click()
    await page.getByRole('banner').getByRole('link', { name: 'Saved (1)' }).click()
    await expect(page.getByTestId('saved-memory-only')).toHaveText(
      'This list is not kept after you close this page. Export it to keep it.',
    )
    await expect(page.getByTestId('saved-row')).toHaveCount(1)
  })
})

test.describe('return to the results', () => {
  /** /api/ requests by route, from the moment of the call to take(). */
  function apiCounter(page: Page) {
    let c: Record<string, number> = {}
    page.on('request', (r) => {
      const m = /^\/api\/([a-z]+)/.exec(new URL(r.url()).pathname)
      if (m) c[m[1]!] = (c[m[1]!] ?? 0) + 1
    })
    return () => {
      const r = c
      c = {}
      return r
    }
  }

  /** The rank of the first result whose top is in the window. */
  const topRank = (page: Page) =>
    page.evaluate(() =>
      Math.min(
        ...Array.from(document.querySelectorAll<HTMLElement>('[data-rank]'))
          .filter((e) => e.getBoundingClientRect().top >= 0)
          .map((e) => Number(e.dataset.rank)),
      ),
    )

  const ways = ['the Back to results link', 'the browser Back'] as const
  for (const [how, view] of ways.flatMap((h) => [[h, 'list'] as const, [h, 'grid'] as const])) {
    test(`by ${how} (${view}): the same depth, mode, view and place in the list; no new search, no health call`, async ({
      page,
    }) => {
      const bodies = await mockApi(page, { search: [200, 'search-100.json'], health: 'health-online.json' })
      const take = apiCounter(page)
      await page.setViewportSize({ width: 1280, height: 800 })
      await page.goto(`/?q=infrared&k=100&mode=text_only${view === 'grid' ? '&view=grid' : ''}`)
      const items = page.locator('[data-rank]')
      await expect(items.first()).toHaveAttribute('aria-setsize', '100')
      await expect(async () => {
        await page.mouse.wheel(0, 600)
        expect(await page.evaluate(() => scrollY)).toBeGreaterThan(1400)
      }).toPass({ timeout: 10_000 })
      const rank = await topRank(page)
      const link = page.locator(`[data-rank="${rank}"]`).getByRole('link').first()
      await link.scrollIntoViewIfNeeded()
      const y = await page.evaluate(() => scrollY)
      await link.click()
      await expect(page.getByRole('img', { name: /^Page / })).toBeVisible()
      take()

      if (how === 'the Back to results link')
        await page.getByRole('link', { name: 'Back to results' }).click()
      else await page.goBack()

      await expect(page).toHaveURL(/[?&]k=100(&|$)/)
      await expect(page).toHaveURL(/[?&]mode=text_only(&|$)/)
      await expect(page.getByRole('radio', { name: view === 'grid' ? 'Grid' : 'List' })).toBeChecked()
      await expect(items.first()).toHaveAttribute('aria-setsize', '100')
      // The clicked result is in view again. The list starts from estimated row heights and then
      // measures the rows, so the position can move by up to one row (a grid row: about 300 px).
      await expect(page.locator(`[data-rank="${rank}"]`)).toBeInViewport()
      const back = await page.evaluate(() => scrollY)
      expect(Math.abs(back - y), `scrollY ${back}, before ${y}`).toBeLessThan(view === 'grid' ? 400 : 200)
      // the map view timer (400 ms) and the status line had time to send
      await page.waitForTimeout(1500)
      const sent = take()
      expect(sent.search ?? 0, 'search').toBe(0)
      expect(sent.health ?? 0, 'health').toBe(0)
      expect(bodies).toEqual([{ query: 'infrared', mode: 'text_only', top_k: 100, terms: 'terms-v1' }])
    })
  }

  test('after a return to the results, the browser Back on /saved still restores its scroll', async ({
    page,
  }) => {
    await mockApi(page, { search: [200, 'search-100.json'] })
    // 40 saved pages: /saved is long enough to scroll
    await page.addInitScript((doc) => {
      const at = '2026-12-17T10:00:00.000Z'
      const saved = Array.from({ length: 40 }, (_, i) => ({
        kind: 'page',
        doc_id: doc,
        page: i + 1,
        accession: null,
        title: null,
        query: null,
        note: null,
        saved_at: at,
        changed_at: at,
      }))
      if (!localStorage.getItem('pdf-rag.saved'))
        localStorage.setItem('pdf-rag.saved', JSON.stringify({ v: 1, saved, recent: [] }))
    }, DOC)
    await page.setViewportSize({ width: 1280, height: 800 })

    // a return to the results first (the search page's own restore)
    await page.goto('/?q=infrared&k=100')
    await page.locator('[data-rank="1"]').getByRole('link').first().click()
    await expect(page.getByRole('img', { name: /^Page / })).toBeVisible()
    await page.goBack()
    await expect(page.locator('[data-rank="1"]')).toBeVisible()
    expect(await page.evaluate(() => history.scrollRestoration)).toBe('auto')

    // then /saved in the same document (the header link): scroll, open a page, browser Back
    await page.getByRole('link', { name: /^Saved/ }).click()
    await expect(page.getByTestId('saved-row')).toHaveCount(40)
    const link = page.getByRole('link', { name: 'Page 25', exact: true })
    await link.scrollIntoViewIfNeeded()
    const y = await page.evaluate(() => scrollY)
    expect(y).toBeGreaterThan(500)
    await link.click()
    await expect(page.getByRole('img', { name: 'Page 25' })).toBeVisible()
    // the reader is at the top of the page view
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.goBack()
    await expect(page.getByTestId('saved-row')).toHaveCount(40)
    // the browser restores the position (the late thumbnails can make it a little shorter)
    await expect(link).toBeInViewport()
    expect(await page.evaluate(() => scrollY)).toBeGreaterThan(y / 2)
    expect(await page.evaluate(() => history.scrollRestoration)).toBe('auto')
  })

  test('a pasted page link goes back with the query only', async ({ page }) => {
    await mockApi(page)
    await page.goto(`/page/${DOC}/4?rid=${search.request_id}&q=infrared`)
    await expect(page.getByRole('link', { name: 'Back to results' })).toHaveAttribute('href', '/?q=infrared')
  })
})
