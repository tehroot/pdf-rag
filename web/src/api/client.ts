import type { ErrorBody, ErrorCode, Overlay, PublicSearchRequest, SearchResponse } from './types'

/** All calls go to the broker paths (/api/*). In dev, the Vite proxy imitates the broker. */
const API = '/api'

/** A failed API call: the contract error code when the body had one, else a code from the transport. */
export class ApiFailure extends Error {
  readonly status: number
  readonly code: ErrorCode | 'network' | 'unexpected'

  constructor(status: number, code: ApiFailure['code'], message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function failure(res: Response): Promise<ApiFailure> {
  try {
    const body = (await res.json()) as Partial<ErrorBody>
    if (body.error?.code) return new ApiFailure(res.status, body.error.code, body.error.message)
  } catch {
    // no JSON body (for example an empty 404, or a proxy page)
  }
  return new ApiFailure(res.status, 'unexpected', `HTTP ${res.status}`)
}

async function send(input: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(input, init)
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    throw new ApiFailure(0, 'network', 'The search service did not answer.')
  }
}

export async function search(req: PublicSearchRequest, signal?: AbortSignal): Promise<SearchResponse> {
  const res = await send(`${API}/search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
    signal,
  })
  if (!res.ok) throw await failure(res)
  return (await res.json()) as SearchResponse
}

export async function overlay(
  requestId: string,
  docId: string,
  page: number,
  signal?: AbortSignal,
): Promise<Overlay> {
  const res = await send(`${API}/overlay/${requestId}/${docId}/${page}`, { signal })
  if (!res.ok) throw await failure(res)
  return (await res.json()) as Overlay
}

/** Page image widths the API serves. */
export type PageWidth = 256 | 512 | 1024

export function pageUrl(docId: string, page: number, width: PageWidth): string {
  return `${API}/page/${docId}/${page}?w=${width}`
}
