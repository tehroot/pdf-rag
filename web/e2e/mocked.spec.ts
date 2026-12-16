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
  const terms = new Set([
    'infrared, imagery',
    'radar, aperture',
    'histogram, contrast',
    'kalman, navigation',
    'fpga, pipeline',
    'focal, array',
    'signal, processor',
    'equalization, detector',
  ])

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
  await mockApi(page, { search: [200, 'depth-preview/search-100.json'] })
  const thumbs = new Set<string>()
  page.on('request', (r) => {
    if (r.url().includes('/api/page/')) thumbs.add(r.url())
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/?q=infrared')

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
  await page.locator('[data-rank="100"] a').click()
  await expect(page).toHaveURL(/\/page\/.+\/100\?rid=0193f6a2-7b5c-7d3e-9f10-0000000000dd&q=infrared$/)

  // the view stays in the URL across a reload; List removes the parameter
  await page.goto('/?q=infrared&view=grid')
  await expect(page.getByRole('radio', { name: 'Grid' })).toBeChecked()
  await page.getByRole('radio', { name: 'List' }).click()
  await expect(page.getByRole('radio', { name: 'List' })).toBeChecked()
  await expect(page).not.toHaveURL(/view=/)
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
