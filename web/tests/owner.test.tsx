// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AppRoutes } from '../src/app/App'
import { countryName } from '../src/owner/country'
import {
  ALPHA_HOT,
  COLD,
  dotRadius,
  dotRgba,
  LIFT_BANDS,
  liftRgb,
  RAMP,
  rampRgb,
  topicPalette,
} from '../src/owner/heat'
import type { OwnerTopic } from '../src/owner/ownerData'

// Synthetic data only (plan owner-query-log-v1 §6): generated queries and ids.
const topic = (id: number, heat: number, lift: number, sessions: number, share = heat): OwnerTopic => ({
  id,
  region: 0,
  size: 100,
  terms: [`term${id}`],
  center: [0.5, 0.5],
  heat,
  share,
  lift,
  sessions,
})

describe('owner heat colors', () => {
  it('bands the lift at 0.5, 2 and 5', () => {
    expect(liftRgb(0.2)).toEqual(LIFT_BANDS[0]!.rgb)
    expect(liftRgb(0.5)).toEqual(LIFT_BANDS[1]!.rgb)
    expect(liftRgb(4.99)).toEqual(LIFT_BANDS[2]!.rgb)
    expect(liftRgb(50)).toEqual(LIFT_BANDS[3]!.rgb)
  })

  it('ramps the absolute heat from the first to the last stop', () => {
    expect(rampRgb(0)).toEqual(RAMP[0])
    expect(rampRgb(1)).toEqual(RAMP[RAMP.length - 1])
    expect(rampRgb(2)).toEqual(RAMP[RAMP.length - 1])
  })

  it('colors hot topics, keeps cold ones faint, and applies the session minimum', () => {
    const topics = [topic(0, 0, 0, 0), topic(1, 0.6, 6, 3), topic(2, 0.4, 1, 1)]
    const lift = topicPalette(topics, 'lift', 1)
    expect([...lift.subarray(0, 4)]).toEqual(COLD)
    expect([...lift.subarray(4, 8)]).toEqual([...LIFT_BANDS[3]!.rgb, ALPHA_HOT])
    expect([...lift.subarray(8, 12)]).toEqual([...LIFT_BANDS[1]!.rgb, ALPHA_HOT])
    const min2 = topicPalette(topics, 'lift', 2)
    expect([...min2.subarray(8, 12)]).toEqual(COLD) // 1 session < 2
    const abs = topicPalette(topics, 'absolute', 1)
    expect([...abs.subarray(4, 7)]).toEqual(RAMP[RAMP.length - 1]) // the largest share
  })

  it('maps dots through the palette; unknown topics are cold', () => {
    const palette = topicPalette([topic(0, 1, 1, 1), topic(1, 0, 0, 0)], 'lift', 1)
    const dots = new Uint16Array([0, 1, 7])
    const rgba = dotRgba(dots, palette)
    expect(rgba[3]).toBe(ALPHA_HOT)
    expect([...rgba.subarray(4, 8)]).toEqual(COLD)
    expect([...rgba.subarray(8, 12)]).toEqual(COLD)
    expect([...dotRadius(dots, palette)]).toEqual([3, 2, 2])
  })
})

// The owner map uses deck.gl (WebGL), which jsdom lacks; here it reports its props only.
vi.mock('../src/owner/OwnerMap', () => ({
  OwnerMap: (p: { marks: unknown[] }) => <div data-testid="owner-map" data-marks={p.marks.length} />,
}))

const RID = '018f0000-0000-7000-8000-000000000001'
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const FILES: Record<string, unknown> = {
  '/owner-data/index.json': {
    generations: [{ generation: 't0', windows: [{ window: '7d', asof: 1_797_000_000, records: 3 }] }],
  },
  '/owner-data/t0/7d/summary.json': {
    window: '7d',
    asof: 1_797_000_000,
    map_generation: 't0',
    include_owner: false,
    records: 3,
    counted: 2,
    owner_left_out: 1,
    sessions: 2,
    clients: 2,
    distinct_queries: 1,
    not_on_map_share: 0.25,
    no_hits: 0,
    total_ms_p50: 900,
    total_ms_p95: 1500,
    per_day: [],
  },
  '/owner-data/t0/7d/topics.json': [topic(0, 1.5, 3, 2)],
  '/owner-data/t0/7d/regions.json': [],
  '/owner-data/t0/7d/queries.json': [
    {
      text: 'synthetic query one',
      norm: 'synthetic query one',
      count: 3,
      sessions: 2,
      clients: 2,
      first: 1_796_990_000,
      last: 1_796_999_000,
      tiers: { anonymous: 3 },
      mean_top_score: 0.5,
      topics: [[0, 0.75]],
      request_ids: [RID],
    },
  ],
  [`/owner-data/t0/footprints/${RID}.json`]: {
    request_id: RID,
    ts: 1_796_999_000,
    map_generation: 't0',
    hits: [
      { rank: 1, doc_id: 'd', page: 1, weight: 0.6, x: 0.2, y: 0.3, topic: 0 },
      { rank: 2, doc_id: 'd', page: 2, weight: 0.4, x: null, y: null, topic: null },
    ],
  },
  '/owner-data/t0/7d/countries.json': [
    { country: 'DE', searches: 1, sessions: 1, records: 2 },
    { country: 'unknown', searches: 1, sessions: 1, records: 1 },
  ],
  '/owner-data/t0/7d/country/DE/summary.json': {
    window: '7d',
    asof: 1_797_000_000,
    map_generation: 't0',
    include_owner: false,
    records: 2,
    counted: 1,
    owner_left_out: 0,
    sessions: 1,
    clients: 1,
    distinct_queries: 1,
    not_on_map_share: 0,
    no_hits: 0,
    total_ms_p50: 800,
    total_ms_p95: 800,
    per_day: [],
    country: 'DE',
    country_not_recorded: 0,
  },
  '/owner-data/t0/7d/country/DE/topics.json': [],
  '/owner-data/t0/7d/country/DE/regions.json': [],
  '/owner-data/t0/7d/country/DE/queries.json': [],
  '/map/t0/meta.json': {
    generation: 't0',
    tiles: { zmax: 1, cap: 8192 },
    pages: { per_shard: 4096, shards: 1 },
    topics: [{ id: 0, region: 0, size: 100, terms: ['alpha'], center: [0.5, 0.5] }],
  },
  '/map/t0/tiles/index.json': {
    format: 'cmtile-index',
    version: 1,
    generation: 't0',
    zmax: 1,
    cap: 8192,
    levels: { '0': [[0, 0, 1, 1]] },
  },
}

function renderOwner() {
  const fetchMock = vi.fn(async (url: string) => (url in FILES ? json(FILES[url]) : json({}, 404)))
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/owner']}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return fetchMock
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('owner page (dev build)', () => {
  it('shows the summary and the queries, and the footprint of a picked query', async () => {
    const fetchMock = renderOwner()
    const q = await screen.findByRole('button', { name: 'synthetic query one' })
    expect(
      await screen.findByText(/3 searches, 2 counted, 1 distinct, 2 sessions; 1 own searches left out/),
    ).toBeTruthy()
    expect((await screen.findByTestId('owner-map')).getAttribute('data-marks')).toBe('0')
    await userEvent.click(q)
    expect(await screen.findByText(/1 hits on the map, 1 not on the map/)).toBeTruthy()
    expect(screen.getByTestId('owner-map').getAttribute('data-marks')).toBe('1')
    expect(fetchMock.mock.calls.map(([u]) => u)).toContain(`/owner-data/t0/footprints/${RID}.json`)
  })

  it('lists searches by country and filters the view to one country', async () => {
    const fetchMock = renderOwner()
    await userEvent.click(await screen.findByRole('tab', { name: 'Countries' }))
    const de = await screen.findByRole('button', { name: /\(DE\)$/ })
    expect(screen.getByRole('button', { name: 'unknown' })).toBeTruthy()
    await userEvent.click(de)
    expect(await screen.findByText(/2 searches, 1 counted, 1 distinct, 1 sessions\./)).toBeTruthy()
    const urls = fetchMock.mock.calls.map(([u]) => u)
    expect(urls).toContain('/owner-data/t0/7d/country/DE/topics.json')
    expect((screen.getByRole('combobox', { name: 'Country' }) as HTMLSelectElement).value).toBe('DE')
  })

  it('names countries, keeps unknown and odd codes', () => {
    expect(countryName('DE')).toBe('Germany (DE)')
    expect(countryName('unknown')).toBe('unknown')
    expect(countryName('ZZ')).toMatch(/ZZ/)
  })

  it('says how to start the data server when there is no owner data', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({}, 502)),
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/owner']}>
          <AppRoutes />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/No owner data/)).toBeTruthy()
  })
})
