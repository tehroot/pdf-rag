import { useQuery } from '@tanstack/react-query'

export type NoticeLevel = 'info' | 'warning' | 'error'

export interface SiteNotice {
  active: boolean
  level: NoticeLevel
  title: string
  message: string
  eta?: string | null
  updated_at?: string | null
}

export type ServiceState = 'online' | 'recovering' | 'degraded' | 'offline'

export interface ServiceStatusItem {
  id: string
  label: string
  status: ServiceState
  detail?: string | null
}

export interface GpuTelemetry {
  name: string
  util_pct: number | null
  mem_used_gb: number | null
  mem_total_gb: number | null
  temp_c: number | null
  power_w: number | null
}

export interface NodeTelemetry {
  role: string
  up: boolean
  uptime_seconds: number | null
  cpu_busy_pct: number | null
  load_1m: number | null
  cpu_cores: number | null
  mem_used_gb: number | null
  mem_total_gb: number | null
  mem_avail_gb: number | null
  swap_used_gb: number | null
  swap_total_gb: number | null
  disk_read_mbs: number | null
  disk_write_mbs: number | null
  gpus?: GpuTelemetry[]
}

export interface OwnerQueryStats {
  generated_at?: string
  total_logged: number
  last_24h: number
  last_7d: number
  flagged_24h: number
  blocked_24h: number
  avg_ms_24h: number | null
  p50_ms_24h: number | null
  p95_ms_24h: number | null
  by_tier_24h: Record<string, number>
  by_region_24h: { region: string; count: number }[]
  hourly_24h: { hour: string; count: number }[]
}

export interface ClusterStats {
  generated_at: string
  overall_status: 'online' | 'degraded' | 'offline'
  services: ServiceStatusItem[]
  corpus: {
    public_documents: number | null
    public_pages: number | null
    text_chunks: number | null
    visual_pages: number | null
    pooled_pages: number | null
    map_generation: string | null
    collections_green: number | null
    collections_total: number | null
    running_optimizations: number | null
  }
  nodes: NodeTelemetry[]
}

export function asOwnerQueryStats(x: unknown): OwnerQueryStats | null {
  if (!x || typeof x !== 'object') return null
  const o = x as Record<string, unknown>
  if (typeof o.total_logged !== 'number' || typeof o.last_24h !== 'number') return null
  return o as unknown as OwnerQueryStats
}

export const NOTICE_URL = '/pages/_status/notice.json'
export const STATS_URL = '/pages/_status/stats.json'

function isNotice(x: unknown): x is SiteNotice {
  if (!x || typeof x !== 'object') return false
  const o = x as Record<string, unknown>
  return (
    typeof o.active === 'boolean' &&
    (o.level === 'info' || o.level === 'warning' || o.level === 'error') &&
    typeof o.title === 'string' &&
    typeof o.message === 'string'
  )
}

/**
 * Operator alert JSON published at /pages/_status/notice.json. Missing (403/404) or inactive
 * returns null silently so normal traffic never sees an error.
 */
export async function fetchSiteNotice(signal?: AbortSignal): Promise<SiteNotice | null> {
  try {
    const res = await fetch(NOTICE_URL, { signal, cache: 'no-cache' })
    if (!res.ok) return null
    const ct = res.headers.get('content-type') ?? ''
    if (!ct.includes('json')) return null
    const data: unknown = await res.json()
    return isNotice(data) && data.active ? data : null
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    return null
  }
}

/**
 * Cluster & query statistics snapshot published periodically at /pages/_status/stats.json.
 * Returns null if the snapshot has not been published yet.
 */
export async function fetchClusterStats(signal?: AbortSignal): Promise<ClusterStats | null> {
  const res = await fetch(STATS_URL, { signal, cache: 'no-cache' })
  if (res.status === 403 || res.status === 404) return null
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const ct = res.headers.get('content-type') ?? ''
  if (!ct.includes('json')) return null
  const data = (await res.json()) as Partial<ClusterStats>
  if (!data || typeof data.generated_at !== 'string' || !Array.isArray(data.services)) return null
  return data as ClusterStats
}

export function useSiteNotice() {
  return useQuery({
    queryKey: ['site-notice'],
    queryFn: ({ signal }) => fetchSiteNotice(signal),
    refetchInterval: 60_000,
    staleTime: 30_000,
    retry: false,
  })
}

export function useClusterStats() {
  return useQuery({
    queryKey: ['cluster-stats'],
    queryFn: ({ signal }) => fetchClusterStats(signal),
    refetchInterval: 60_000,
    staleTime: 30_000,
    retry: false,
  })
}
