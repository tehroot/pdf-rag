import { useQuery } from '@tanstack/react-query'
import { ApiFailure, overlay, search } from './client'
import type { SearchMode } from './types'

/** 4xx answers do not change on a retry; a busy or unavailable service can. */
function retry(count: number, error: unknown): boolean {
  if (error instanceof ApiFailure && error.status >= 400 && error.status < 500) return false
  return count < 1
}

export function useSearch(query: string, mode: SearchMode) {
  return useQuery({
    queryKey: ['search', query, mode],
    queryFn: ({ signal }) => search({ query, mode }, signal),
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
    queryFn: ({ signal }) => overlay(requestId as string, docId, page, signal),
    enabled: requestId != null,
    staleTime: Infinity,
    retry,
  })
}
