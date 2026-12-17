import { useQuery } from '@tanstack/react-query'

/**
 * Owner export files (plan owner-query-log-v1 §5.6), V1: served on the loopback address by
 * `ownerlog serve` and proxied by the dev server at /owner-data/*. The production build has no
 * owner route (App.tsx), so this module is in dev builds only. V3 changes only OWNER_DATA.
 */
export const OWNER_DATA = '/owner-data'

export const WINDOWS = ['24h', '7d', '30d', 'all'] as const
export type Window = (typeof WINDOWS)[number]

export interface OwnerIndex {
  generations: { generation: string; windows: { window: Window; asof: number; records: number }[] }[]
}

export interface OwnerSummary {
  window: Window
  asof: number
  map_generation: string
  include_owner: boolean
  records: number
  counted: number
  owner_left_out: number
  sessions: number
  clients: number
  distinct_queries: number
  not_on_map_share: number
  no_hits: number
  total_ms_p50: number | null
  total_ms_p95: number | null
  per_day: [number, number][]
  /** the country filter of these files (null = all); absent in exports from before the field */
  country?: string | null
  /** searches from before the country field (logged since 2026-12-17 18:55 UTC) */
  country_not_recorded?: number
}

/** Searches by country (ISO 3166-1 alpha-2, or "unknown"); searches and sessions follow the heat rules. */
export interface OwnerCountry {
  country: string
  searches: number
  sessions: number
  records: number
}

export const COUNTRY_RE = /^([A-Z]{2}|unknown)$/

export interface OwnerTopic {
  id: number
  region: number | null
  size: number
  terms: string[]
  center: [number, number] | null
  heat: number
  share: number
  lift: number
  sessions: number
}

export interface OwnerRegion {
  id: number
  terms: string[]
  size: number
  heat: number
  share: number
  lift: number
  sessions: number
}

export interface OwnerQuery {
  text: string
  norm: string
  count: number
  sessions: number
  clients: number
  first: number
  last: number
  tiers: Record<string, number>
  mean_top_score: number | null
  topics: [number, number][]
  request_ids: string[]
}

export interface Footprint {
  request_id: string
  ts: number
  map_generation: string
  hits: {
    rank: number
    doc_id: string
    page: number
    weight: number
    x: number | null
    y: number | null
    topic: number | null
  }[]
}

export interface OwnerWindow {
  summary: OwnerSummary
  topics: OwnerTopic[]
  regions: OwnerRegion[]
  queries: OwnerQuery[]
}

const SAFE = /^[A-Za-z0-9_-]+$/

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { cache: 'no-store' })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return (await res.json()) as T
}

export function useOwnerIndex() {
  return useQuery({
    queryKey: ['owner', 'index'],
    queryFn: () => getJson<OwnerIndex>(`${OWNER_DATA}/index.json`),
    retry: false,
  })
}

/** The files of one window; with a country, the files of that country only (<window>/country/<CC>/). */
export function useOwnerWindow(generation: string | null, window: Window, country: string | null = null) {
  return useQuery({
    queryKey: ['owner', 'window', generation, window, country],
    queryFn: async (): Promise<OwnerWindow> => {
      if (!generation || !SAFE.test(generation)) throw new Error('bad generation')
      if (country != null && !COUNTRY_RE.test(country)) throw new Error('bad country')
      const base = `${OWNER_DATA}/${generation}/${window}${country ? `/country/${country}` : ''}`
      const [summary, topics, regions, queries] = await Promise.all([
        getJson<OwnerSummary>(`${base}/summary.json`),
        getJson<OwnerTopic[]>(`${base}/topics.json`),
        getJson<OwnerRegion[]>(`${base}/regions.json`),
        getJson<OwnerQuery[]>(`${base}/queries.json`),
      ])
      return { summary, topics, regions, queries }
    },
    enabled: generation != null,
    retry: false,
  })
}

/** countries.json of a window; [] for exports from before the field (404). */
export function useOwnerCountries(generation: string | null, window: Window) {
  return useQuery({
    queryKey: ['owner', 'countries', generation, window],
    queryFn: async (): Promise<OwnerCountry[]> => {
      if (!generation || !SAFE.test(generation)) throw new Error('bad generation')
      const res = await fetch(`${OWNER_DATA}/${generation}/${window}/countries.json`, { cache: 'no-store' })
      if (res.status === 404) return []
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      return (await res.json()) as OwnerCountry[]
    },
    enabled: generation != null,
    retry: false,
  })
}

export function useFootprint(generation: string | null, requestId: string | null) {
  return useQuery({
    queryKey: ['owner', 'footprint', generation, requestId],
    queryFn: () => {
      if (!generation || !requestId || !SAFE.test(generation) || !SAFE.test(requestId))
        throw new Error('bad id')
      return getJson<Footprint>(`${OWNER_DATA}/${generation}/footprints/${requestId}.json`)
    },
    enabled: generation != null && requestId != null,
    retry: false,
  })
}
