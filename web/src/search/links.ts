import type { Hit } from '../api/types'

/** The page view of a hit, with the request id for the overlay. */
export function hitLink(hit: Hit, requestId: string, query: string): string {
  return `/page/${hit.doc_id}/${hit.page}?${new URLSearchParams({ rid: requestId, q: query })}`
}
