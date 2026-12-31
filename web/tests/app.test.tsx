// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import busy from '../e2e/fixtures/error-busy.json'
import expired from '../e2e/fixtures/error-query-expired.json'
import overlay from '../e2e/fixtures/overlay.json'
import search from '../e2e/fixtures/search.json'
import searchEmpty from '../e2e/fixtures/search-empty.json'
import { AppRoutes } from '../src/app/App'
import { clearTerms, storeTerms } from '../src/terms/terms'

// The map pane loads lazily (deck.gl) and uses ResizeObserver and WebGL, which jsdom lacks. When
// its chunk arrives during a test (a slow CI runner), its error unmounts the whole tree. The map
// has its own unit tests and the e2e; here it is an empty pane.
vi.mock('../src/map/MapPane', () => ({ MapPane: () => null }))

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

function renderAt(path: string, fetchImpl: (url: string, init?: RequestInit) => Promise<Response>) {
  // No map files here: jsdom has no WebGL; the map has its own unit tests and the e2e.
  // Page images load through fetch (pageSlots): an image body; jsdom gives no final URL.
  const fetchMock = vi.fn((url: string, init?: RequestInit) =>
    url.startsWith('/map/') || url === '/api/health' || url.startsWith('/pages/_status/')
      ? Promise.resolve(new Response(null, { status: 404 }))
      : url.startsWith('/api/page/')
        ? Promise.resolve(new Response('png', { status: 200 })) // a string body: a jsdom Blob is not readable by Node 22's Response
        : fetchImpl(url, init),
  )
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return fetchMock
}

// The search terms are accepted here; tests/terms.test.tsx tests the gate.
beforeEach(() => storeTerms())

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  clearTerms()
})

describe('search view', () => {
  it('runs the query from the URL and lists the hits with links that carry the request id', async () => {
    const fetchMock = renderAt('/?q=infrared', async () => json(search))

    const links = await screen.findAllByRole('link', { name: /ADA459530|Infrared focal|Untitled/ })
    expect(links).toHaveLength(3)
    expect(links[0]?.getAttribute('href')).toBe(
      `/page/6f1c0c3e-1111-5222-8333-444455556666/4?rid=${search.request_id}&q=infrared`,
    )
    expect(screen.getByText(/page 4 \(text on 3–4\)/)).toBeTruthy()
    expect(screen.getByText('No text for this page.')).toBeTruthy()
    expect(screen.getByText(/weak match/)).toBeTruthy()

    const [url, init] = fetchMock.mock.calls.find(([u]) => String(u) === '/api/search') ?? []
    expect(url).toBe('/api/search')
    expect(JSON.parse(String(init?.body))).toEqual({
      query: 'infrared',
      mode: 'auto',
      top_k: 5,
      terms: 'terms-v1',
    })
  })

  it('sends text_only from the checkbox and shows a fallback note and no results', async () => {
    const fetchMock = renderAt('/', async () => json(searchEmpty))
    await userEvent.type(screen.getByRole('searchbox'), 'radar')
    await userEvent.click(screen.getByRole('checkbox', { name: 'Text only' }))
    await userEvent.click(screen.getByRole('button', { name: 'Search' }))

    expect(await screen.findByText('No results.')).toBeTruthy()
    expect(screen.getByText(/Page image matching is not available now/)).toBeTruthy()
    expect(JSON.parse(String(fetchMock.mock.calls.find(([u]) => u === '/api/search')?.[1]?.body))).toEqual({
      query: 'radar',
      mode: 'text_only',
      top_k: 5,
      terms: 'terms-v1',
    })
  })

  it('shows the contract message of an error', async () => {
    renderAt('/?q=x', async () => json(busy, 503))
    // 5d §3: a busy service has its own text (no automatic retry: a retry would count against the quota)
    expect(await screen.findByText('The search service is busy. Try again in a few seconds.')).toBeTruthy()
  })

  it('shows a plain message when the service does not answer', async () => {
    renderAt('/?q=x', async () => {
      throw new TypeError('fetch failed')
    })
    expect(await screen.findByText(/did not answer/, {}, { timeout: 4000 })).toBeTruthy()
  })
})

describe('page view', () => {
  const page = `/page/6f1c0c3e-1111-5222-8333-444455556666/4?rid=${search.request_id}&q=infrared`

  it('loads the overlay for a hit page and shows the opacity control', async () => {
    const fetchMock = renderAt(page, async () => json(overlay))
    expect(await screen.findByRole('slider')).toBeTruthy()
    expect(screen.getByTestId('overlay')).toBeTruthy()
    expect((await screen.findByRole('img', { name: 'Page 4' })).getAttribute('src')).toBe(
      '/api/page/6f1c0c3e-1111-5222-8333-444455556666/4?w=1024',
    )
    expect(fetchMock.mock.calls.map(([u]) => u).filter((u) => u.startsWith('/api/overlay/'))).toEqual([
      `/api/overlay/${search.request_id}/6f1c0c3e-1111-5222-8333-444455556666/4`,
    ])
    expect(screen.getByRole('link', { name: 'Back to results' }).getAttribute('href')).toBe('/?q=infrared')
  })

  it('explains an expired highlight', async () => {
    renderAt(page, async () => json(expired, 404))
    expect(await screen.findByText(/has expired/)).toBeTruthy()
  })

  it('asks for no overlay without a request id (a page opened from the map)', async () => {
    const fetchMock = renderAt('/page/6f1c0c3e-1111-5222-8333-444455556666/2', async () => json({}))
    expect(await screen.findByRole('img', { name: 'Page 2' })).toBeTruthy()
    expect(screen.queryByRole('slider')).toBeNull()
    // the copy first (no copy in this stub: the JSON answer is not an image), then the broker
    expect(
      fetchMock.mock.calls
        .map(([u]) => u)
        .filter((u) => u !== '/api/health' && !u.startsWith('/pages/_status/')),
    ).toEqual([
      '/pages/6f1c0c3e-1111-5222-8333-444455556666/2/1024.png',
      '/api/page/6f1c0c3e-1111-5222-8333-444455556666/2?w=1024',
    ])
  })
})
