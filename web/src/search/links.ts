import type { Hit } from '../api/types'
import type { PageInfo } from '../saved/store'

/** The page view of a hit, with the request id for the overlay. */
export function hitLink(hit: Hit, requestId: string, query: string): string {
  return `/page/${hit.doc_id}/${hit.page}?${new URLSearchParams({ rid: requestId, q: query })}`
}

/** What the page view cannot read from its URL: the document's name (router state; lost on reload). */
export type PageState = { title: string | null; accession: string | null }

export function hitState(hit: Hit): PageState {
  return { title: hit.title, accession: hit.accession }
}

export function readPageState(state: unknown): PageState {
  const s = (state ?? {}) as Partial<Record<keyof PageState, unknown>>
  return {
    title: typeof s.title === 'string' ? s.title : null,
    accession: typeof s.accession === 'string' ? s.accession : null,
  }
}

/** A hit as a saved page: its page, its document and the search that found it. */
export function hitInfo(hit: Hit, query: string): PageInfo {
  return { doc_id: hit.doc_id, page: hit.page, accession: hit.accession, title: hit.title, query }
}
