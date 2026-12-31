// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '../src/app/App'
import type { ClusterStats, SiteNotice } from '../src/status/statusApi'
import { clearTerms, storeTerms } from '../src/terms/terms'

vi.mock('../src/map/MapPane', () => ({ MapPane: () => null }))

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const HEALTH_OFFLINE = {
  status: 'offline',
  queue: { jobs: 0, cap: 128 },
  tier: 'anonymous',
  limits: { searches: 250, pages: 10000 },
  used: { searches: 1, pages: 2 },
  reset_at: 1800000000,
  terms_accepted: null,
}

const HEALTH_ONLINE = { ...HEALTH_OFFLINE, status: 'online' }

const SAMPLE_NOTICE: SiteNotice = {
  active: true,
  level: 'warning',
  title: 'Search Index Recovery',
  message: 'Vector index WAL recovery is in progress. Map browsing stays online.',
  eta: '~15:30 EST',
  updated_at: '2026-12-31T12:30:00-05:00',
}

const SAMPLE_OWNER_QUERIES = {
  total_logged: 420,
  last_24h: 85,
  last_7d: 310,
  flagged_24h: 6,
  blocked_24h: 4,
  avg_ms_24h: 412,
  p50_ms_24h: 290,
  p95_ms_24h: 1450,
  by_tier_24h: { public: 72, authenticated: 13 },
  by_region_24h: [
    { region: 'North America', count: 68 },
    { region: 'Europe', count: 17 },
  ],
  hourly_24h: [
    { hour: '16:00', count: 12 },
    { hour: '17:00', count: 24 },
  ],
}

const HEALTH_OWNER = { ...HEALTH_ONLINE, tier: 'owner', query_stats: SAMPLE_OWNER_QUERIES }
const HEALTH_MEMBER = { ...HEALTH_ONLINE, tier: 'member' }

const SAMPLE_STATS: ClusterStats = {
  generated_at: '2026-12-31T17:30:00Z',
  overall_status: 'degraded',
  services: [
    { id: 'qdrant_main', label: 'Primary Vector Index', status: 'recovering', detail: 'Replaying WAL' },
    { id: 'qdrant_pooled', label: 'Visual Pooled Index (NVMe)', status: 'online', detail: '5,152,598 pages' },
  ],
  corpus: {
    public_documents: 64552,
    public_pages: 4761186,
    text_chunks: 12369751,
    visual_pages: 5152598,
    pooled_pages: 5152598,
    map_generation: 'g3',
    collections_green: 11,
    collections_total: 12,
    running_optimizations: 1,
  },
  nodes: [
    {
      role: 'Search & Vector Node',
      up: true,
      uptime_seconds: 22000,
      cpu_busy_pct: 14.2,
      load_1m: 2.4,
      cpu_cores: 96,
      mem_used_gb: 170.5,
      mem_total_gb: 377.0,
      mem_avail_gb: 206.5,
      swap_used_gb: 0,
      swap_total_gb: 47.0,
      disk_read_mbs: 42.5,
      disk_write_mbs: 68.1,
    },
    {
      role: 'GPU Compute Node',
      up: true,
      uptime_seconds: 86400 * 3,
      cpu_busy_pct: 4.5,
      load_1m: 0.8,
      cpu_cores: 24,
      mem_used_gb: 28.0,
      mem_total_gb: 128.0,
      mem_avail_gb: 100.0,
      swap_used_gb: 0,
      swap_total_gb: 16.0,
      disk_read_mbs: 0.2,
      disk_write_mbs: 0.5,
      gpus: [
        { name: 'RTX A4500', util_pct: 12, mem_used_gb: 6.4, mem_total_gb: 20.0, temp_c: 44, power_w: 38 },
      ],
    },
  ],
}

function renderApp(path: string, opts: { health?: unknown; notice?: unknown; stats?: unknown } = {}) {
  const fetchMock = vi.fn((url: string) => {
    if (url === '/api/health')
      return Promise.resolve(opts.health ? json(opts.health) : new Response(null, { status: 404 }))
    if (url === '/pages/_status/notice.json')
      return Promise.resolve(opts.notice ? json(opts.notice) : new Response(null, { status: 404 }))
    if (url === '/pages/_status/stats.json')
      return Promise.resolve(opts.stats ? json(opts.stats) : new Response(null, { status: 404 }))
    return Promise.resolve(new Response(null, { status: 404 }))
  })
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  storeTerms()
  sessionStorage.clear()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  sessionStorage.clear()
  clearTerms()
})

describe('system status banner & popup', () => {
  it('shows automatic banner and dismissible popup when /api/health reports offline', async () => {
    renderApp('/', { health: HEALTH_OFFLINE })
    expect(await screen.findByTestId('system-status-banner')).toBeTruthy()
    expect(screen.getByTestId('system-status-popup')).toBeTruthy()
    expect(screen.getAllByText(/Search is temporarily unavailable/).length).toBeGreaterThan(0)

    await userEvent.click(screen.getByRole('button', { name: /Dismiss/ }))
    expect(screen.queryByTestId('system-status-popup')).toBeNull()
    // Top banner stays visible after dismissing the popup
    expect(screen.getByTestId('system-status-banner')).toBeTruthy()
  })

  it('prefers active operator notice over generic offline alert', async () => {
    renderApp('/', { health: HEALTH_OFFLINE, notice: SAMPLE_NOTICE })
    const banner = await screen.findByTestId('system-status-banner')
    expect(banner.textContent).toContain('Search Index Recovery')
    expect(banner.textContent).toContain('~15:30 EST')
    expect(screen.getByTestId('system-status-popup').textContent).toContain('WAL recovery is in progress')
  })

  it('shows no banner or popup when online and no operator notice is active', async () => {
    renderApp('/', { health: HEALTH_ONLINE })
    expect(await screen.findByTestId('status-line')).toBeTruthy()
    expect(screen.queryByTestId('system-status-banner')).toBeNull()
    expect(screen.queryByTestId('system-status-popup')).toBeNull()
  })
})

describe('cluster & query statistics page (/status)', () => {
  it('renders cluster telemetry publicly but hides query statistics from non-owners', async () => {
    renderApp('/status', { health: HEALTH_MEMBER, stats: SAMPLE_STATS })
    expect(await screen.findByText('Primary Vector Index')).toBeTruthy()
    expect(screen.getByText('Visual Pooled Index (NVMe)')).toBeTruthy()
    expect(screen.getByText('12,369,751')).toBeTruthy()
    expect(screen.getByText('64,552 docs')).toBeTruthy()
    expect(screen.getByText('Search & Vector Node')).toBeTruthy()
    expect(screen.getByText('GPU Compute Node')).toBeTruthy()
    expect(screen.getByText('RTX A4500')).toBeTruthy()
    expect(screen.queryByTestId('owner-query-stats')).toBeNull()
    expect(screen.queryByText('North America')).toBeNull()
  })

  it('renders owner-only query statistics when signed in as owner', async () => {
    renderApp('/status', { health: HEALTH_OWNER, stats: SAMPLE_STATS })
    expect(await screen.findByTestId('owner-query-stats')).toBeTruthy()
    expect(screen.getByText('290 ms')).toBeTruthy()
    expect(screen.getByText('North America')).toBeTruthy()
    expect(screen.getByText('85')).toBeTruthy()
  })
})
