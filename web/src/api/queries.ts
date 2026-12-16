import { useQuery } from '@tanstack/react-query'
import { ApiFailure, health, overlay, search } from './client'
import { setJobStatus } from './jobs'
import type { SearchMode } from './types'

/**
 * Only a network fault is retried. A 4xx does not change on a retry; a search refused with 503
 * (busy, home_offline) is the person's choice to repeat; a timed-out or failed job has already
 * used the quota.
 */
function retry(count: number, error: unknown): boolean {
  return error instanceof ApiFailure && error.code === 'network' && count < 1
}

/** The key of a search in the job-status store (for "Waiting in the queue"). */
export const searchStatusKey = (query: string, mode: SearchMode, topK: number) =>
  `search|${query}|${mode}|${topK}`

export function useSearch(query: string, mode: SearchMode, topK: number) {
  const key = searchStatusKey(query, mode, topK)
  return useQuery({
    queryKey: ['search', query, mode, topK],
    queryFn: async ({ signal }) => {
      try {
        return await search({ query, mode, top_k: topK }, { signal, onStatus: (s) => setJobStatus(key, s) })
      } finally {
        setJobStatus(key, null)
      }
    },
    enabled: query.length > 0,
    // A result keeps its request_id, which the overlay needs for 10 minutes.
    staleTime: 9 * 60 * 1000,
    gcTime: 10 * 60 * 1000,
    retry,
  })
}

export function useOverlay(requestId: string | null, docId: string, page: number) {
  return useQuery({
    queryKey: ['overlay', requestId, docId, page],
    queryFn: ({ signal }) => overlay(requestId as string, docId, page, { signal }),
    enabled: requestId != null,
    staleTime: Infinity,
    retry,
  })
}

/**
 * GET /api/health. `signedIn` is part of the key: the tier and the counters change with the
 * sign-in. Invalidated after each search (SearchPage). No retry: without the route (the dev
 * server, an old broker) the status line just does not show.
 */
export function useHealth(signedIn: boolean) {
  return useQuery({
    queryKey: ['health', signedIn],
    queryFn: ({ signal }) => health(signal),
    refetchInterval: 60_000,
    staleTime: 10_000,
    retry: false,
  })
}
