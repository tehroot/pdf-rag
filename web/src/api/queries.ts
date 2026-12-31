import { useQuery } from '@tanstack/react-query'
import { ApiFailure, health, overlay, search } from './client'
import { setJobStatus } from './jobs'
import { termsField } from '../terms/terms'
import type { SearchMode } from './types'

/**
 * Only a network fault (once) and API Gateway's throttle (twice) are retried. A throttled
 * request never reached the broker, so a retry uses no quota. A 4xx does not change on a retry;
 * a search refused with 503 (busy, home_offline) is the person's choice to repeat; a timed-out
 * or failed job has already used the quota.
 */
function retry(count: number, error: unknown): boolean {
  if (!(error instanceof ApiFailure)) return false
  // rate_limited: a retry before Retry-After keeps the WAF block going; the person searches again
  if (error.code === 'rate_limited') return false
  if (error.code === 'throttled') return count < THROTTLE_RETRY_MS.length
  return error.code === 'network' && count < 1
}

/**
 * Waits before the retries of a throttled search or overlay. The site-wide search limit is one
 * request in 10 s (API Gateway, burst 1): the second retry comes after that window.
 */
const THROTTLE_RETRY_MS = [4000, 8000]

function retryDelay(attempt: number, error: unknown): number {
  if (error instanceof ApiFailure && error.code === 'throttled') {
    const step = THROTTLE_RETRY_MS[attempt] ?? 8000
    return Math.max(step, (error.retryAfter ?? 0) * 1000) + Math.floor(Math.random() * 1000)
  }
  return Math.min(1000 * 2 ** attempt, 30_000)
}

/** The key of a search in the job-status store (for "Waiting in the queue"). */
export const searchStatusKey = (query: string, mode: SearchMode, topK: number) =>
  `search|${query}|${mode}|${topK}`

/**
 * A search. `allowed`: the search terms are accepted (useTermsGate); before that no search is
 * sent, also for a ?q= link. The body carries the accepted version (`terms`) when this browser
 * accepted it; a signed-in account that accepted in another browser sends none (the API reads
 * the account's record).
 */
export function useSearch(query: string, mode: SearchMode, topK: number, allowed = true) {
  const key = searchStatusKey(query, mode, topK)
  return useQuery({
    queryKey: ['search', query, mode, topK],
    queryFn: async ({ signal }) => {
      try {
        return await search(
          { query, mode, top_k: topK, ...termsField() },
          { signal, onStatus: (s) => setJobStatus(key, s) },
        )
      } finally {
        setJobStatus(key, null)
      }
    },
    enabled: allowed && query.length > 0,
    // A result keeps its request_id, which the overlay needs for 10 minutes.
    staleTime: 9 * 60 * 1000,
    gcTime: 10 * 60 * 1000,
    retry,
    retryDelay,
  })
}

export function useOverlay(requestId: string | null, docId: string, page: number) {
  return useQuery({
    queryKey: ['overlay', requestId, docId, page],
    queryFn: ({ signal }) => overlay(requestId as string, docId, page, { signal }),
    enabled: requestId != null,
    staleTime: Infinity,
    retry,
    retryDelay,
  })
}

/**
 * GET /api/health. `signedIn` is part of the key: the tier and the counters change with the
 * sign-in. Invalidated after each search (SearchPage). No retry: without the route (the dev
 * server, an old broker) the status line just does not show. A remount of the status line (a
 * return from a page view) in the refetch interval uses the cached answer.
 */
export function useHealth(signedIn: boolean) {
  return useQuery({
    queryKey: ['health', signedIn],
    queryFn: ({ signal }) => health(signal),
    refetchInterval: (q) => (q.state.data?.status === 'offline' ? 30_000 : 60_000),
    staleTime: 30_000,
    retry: false,
  })
}
