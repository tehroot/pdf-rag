// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import search from '../e2e/fixtures/search.json'
import { AppRoutes } from '../src/app/App'
import { AuthContext, type Auth } from '../src/auth/context'
import { TERMS_VERSION, clearTerms, storedTerms, storeTerms, termsField } from '../src/terms/terms'
import { TermsFull, TermsSummary } from '../src/terms/TermsText'

// The map pane loads lazily (deck.gl) and uses ResizeObserver and WebGL, which jsdom lacks. When
// its chunk arrives during a test (a slow CI runner), its error unmounts the whole tree. The map
// has its own unit tests and the e2e; here it is an empty pane.
vi.mock('../src/map/MapPane', () => ({ MapPane: () => null }))

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const HEALTH = {
  status: 'online',
  queue: { jobs: 0, cap: 20 },
  tier: 'member',
  limits: { searches: 500, pages: 20000 },
  used: { searches: 0, pages: 0 },
  reset_at: 1_800_000_000,
}

/** The app with a mocked fetch; /api/health answers `health` (or 404), /api/search `searchAnswer`. */
function renderAt(
  at: string,
  opts: { health?: object; search?: () => Response; auth?: Auth['status'] } = {},
) {
  const fetchMock = vi.fn((url: string) => {
    if (url === '/api/health')
      return Promise.resolve(opts.health ? json(opts.health) : new Response(null, { status: 404 }))
    if (url === '/api/search') return Promise.resolve(opts.search ? opts.search() : json(search))
    return Promise.resolve(new Response(null, { status: 404 }))
  })
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const auth: Auth = {
    status: opts.auth ?? 'disabled',
    email: null,
    problem: null,
    signIn: () => {},
    signOut: () => {},
  }
  render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={[at]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  const searches = () =>
    fetchMock.mock.calls
      .filter(([u]) => u === '/api/search')
      .map(
        (c) => JSON.parse(String((c as unknown as [string, RequestInit])[1].body)) as Record<string, unknown>,
      )
  return { fetchMock, searches }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  clearTerms()
})

describe('the store', () => {
  it('keeps the accepted version; another version or none is not accepted', () => {
    expect(storedTerms()).toBeNull()
    expect(termsField()).toEqual({})
    storeTerms()
    expect(storedTerms()).toBe(TERMS_VERSION)
    expect(termsField()).toEqual({ terms: TERMS_VERSION })
    localStorage.setItem('pdf-rag.terms', 'terms-v0')
    expect(termsField()).toEqual({})
    clearTerms()
    expect(storedTerms()).toBeNull()
  })

  it('keeps the acceptance in memory when localStorage refuses', () => {
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    storeTerms()
    expect(termsField()).toEqual({ terms: TERMS_VERSION })
    set.mockRestore()
  })
})

describe('the gate', () => {
  it('shows in place of the search form; a ?q= link waits; Accept runs it with the version and focuses the box', async () => {
    const { searches } = renderAt('/?q=infrared')
    const gate = await screen.findByRole('region', { name: 'Search terms' })
    expect(gate).toBeTruthy()
    expect(screen.queryByRole('searchbox')).toBeNull()
    expect(screen.queryByText('Searching…')).toBeNull()
    await new Promise((r) => setTimeout(r, 50))
    expect(searches()).toEqual([])

    await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await screen.findAllByRole('link', { name: /ADA459530|Infrared focal|Untitled/ })
    expect(searches()).toEqual([{ query: 'infrared', mode: 'auto', top_k: 5, terms: TERMS_VERSION }])
    expect(storedTerms()).toBe(TERMS_VERSION)
    expect(document.activeElement).toBe(screen.getByRole('searchbox'))
    expect(screen.queryByRole('region', { name: 'Search terms' })).toBeNull()
    expect(screen.getByRole('link', { name: 'Terms of use' }).getAttribute('href')).toBe('/terms')
  })

  it('works from the keyboard: Tab to Accept, Enter', async () => {
    renderAt('/')
    await screen.findByRole('region', { name: 'Search terms' })
    const accept = screen.getByRole('button', { name: 'Accept' })
    accept.focus()
    await userEvent.keyboard('{Enter}')
    expect(await screen.findByRole('searchbox')).toBeTruthy()
  })

  it('shows again for an older stored version', async () => {
    localStorage.setItem('pdf-rag.terms', 'terms-v0')
    renderAt('/')
    expect(await screen.findByRole('region', { name: 'Search terms' })).toBeTruthy()
  })

  it('links to the full terms', async () => {
    renderAt('/')
    await userEvent.click(await screen.findByRole('link', { name: 'Read the full terms' }))
    expect(await screen.findByRole('heading', { name: 'Terms of use: search logging' })).toBeTruthy()
    expect(screen.getByText(`Version ${TERMS_VERSION}`)).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Back to search' }).getAttribute('href')).toBe('/')
  })

  it('a 403 terms_required clears the acceptance and shows the gate; Accept sends the search again', async () => {
    storeTerms()
    let n = 0
    const { searches } = renderAt('/?q=radar', {
      search: () =>
        n++ === 0
          ? json({ error: { code: 'terms_required', message: 'Accept the search terms first.' } }, 403)
          : json(search),
    })
    await screen.findByRole('region', { name: 'Search terms' })
    expect(storedTerms()).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await screen.findAllByRole('link', { name: /ADA459530|Infrared focal|Untitled/ })
    expect(searches()).toHaveLength(2)
  })
})

describe('signed in', () => {
  it('an account that accepted sees no gate in a new browser and sends no version', async () => {
    const { searches } = renderAt('/?q=radar', {
      auth: 'signedIn',
      health: { ...HEALTH, terms_accepted: TERMS_VERSION },
    })
    await screen.findAllByRole('link', { name: /ADA459530|Infrared focal|Untitled/ })
    expect(screen.queryByRole('region', { name: 'Search terms' })).toBeNull()
    expect(searches()).toEqual([{ query: 'radar', mode: 'auto', top_k: 5 }])
  })

  it('an account that has not accepted gets the gate (also with an older version)', async () => {
    renderAt('/', { auth: 'signedIn', health: { ...HEALTH, terms_accepted: 'terms-v0' } })
    expect(await screen.findByRole('region', { name: 'Search terms' })).toBeTruthy()
  })

  it('an old broker without terms_accepted: the gate', async () => {
    renderAt('/', { auth: 'signedIn', health: HEALTH })
    expect(await screen.findByRole('region', { name: 'Search terms' })).toBeTruthy()
  })

  it('no gate flash while the health answer of a signed-in caller loads', async () => {
    let release: (r: Response) => void = () => {}
    const fetchMock = vi.fn((url: string) =>
      url === '/api/health' ? new Promise<Response>((r) => (release = r)) : Promise.resolve(json(search)),
    )
    vi.stubGlobal('fetch', fetchMock)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <AuthContext.Provider
          value={{ status: 'signedIn', email: null, problem: null, signIn: () => {}, signOut: () => {} }}
        >
          <MemoryRouter initialEntries={['/']}>
            <AppRoutes />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.queryByRole('region', { name: 'Search terms' })).toBeNull()
    expect(screen.queryByRole('searchbox')).toBeNull()
    release(json({ ...HEALTH, terms_accepted: TERMS_VERSION }))
    await waitFor(() => expect(screen.getByRole('searchbox')).toBeTruthy())
  })
})

describe('the text', () => {
  function textOf(el: React.ReactElement): string {
    const { container, unmount } = render(<MemoryRouter>{el}</MemoryRouter>)
    const t = container.textContent ?? ''
    unmount()
    return t
  }

  it('has no counts: the summary no digit; the full text only the version id, IPv4/IPv6 and the firewall hours', () => {
    expect(textOf(<TermsSummary />)).not.toMatch(/\d/)
    const full = textOf(<TermsFull />)
      .replaceAll(TERMS_VERSION, '')
      .replace('up to 3 hours', '')
      .replaceAll(/IPv[46]/g, '')
    expect(full).not.toMatch(/\d/)
    expect(textOf(<TermsFull />)).toContain(`Version ${TERMS_VERSION}`)
  })

  it('no web text says "90 days" (retention has no fixed deletion date)', () => {
    const files: string[] = []
    const walk = (d: string) => {
      for (const f of readdirSync(d)) {
        const p = path.join(d, f)
        if (statSync(p).isDirectory()) walk(p)
        else if (/\.(ts|tsx|html)$/.test(f)) files.push(p)
      }
    }
    walk(path.join(import.meta.dirname, '..', 'src'))
    files.push(path.join(import.meta.dirname, '..', 'index.html'))
    for (const f of files) expect(readFileSync(f, 'utf8'), f).not.toMatch(/90 days/)
  })
})
