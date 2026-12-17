import type { Hit } from '../api/types'
import type { PageInfo } from '../saved/store'
import { safeBack } from './returnTo'

/** The page view of a hit, with the request id for the overlay. */
export function hitLink(hit: Hit, requestId: string, query: string): string {
  return `/page/${hit.doc_id}/${hit.page}?${new URLSearchParams({ rid: requestId, q: query })}`
}

/**
 * What the page view cannot read from its URL (router state: kept on a reload of the tab, lost
 * in a pasted link): the document's name, and the full search URL to go back to (`back`, with
 * the depth, mode, view and map; returnTo.ts).
 */
export type PageState = { title: string | null; accession: string | null; back: string | null }

export function hitState(hit: Hit, back: string | null = null): PageState {
  return { title: hit.title, accession: hit.accession, back }
}

export function readPageState(state: unknown): PageState {
  const s = (state ?? {}) as Partial<Record<keyof PageState, unknown>>
  return {
    title: typeof s.title === 'string' ? s.title : null,
    accession: typeof s.accession === 'string' ? s.accession : null,
    back: safeBack(s.back),
  }
}

/** A hit as a saved page: its page, its document and the search that found it. */
export function hitInfo(hit: Hit, query: string): PageInfo {
  return { doc_id: hit.doc_id, page: hit.page, accession: hit.accession, title: hit.title, query }
}
