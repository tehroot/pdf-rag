import { accessToken, reportTokenRefused } from '../auth/token'
import { JOB_TIME_CAP_MS, retryAfterMs, settle } from './jobs'
import type {
  BrokerHealth,
  ErrorBody,
  ErrorCode,
  JobStatus,
  Overlay,
  PublicSearchRequest,
  SearchResponse,
} from './types'

/** All calls go to the broker paths (/api/*). In dev, the Vite proxy imitates the broker. */
const API = '/api'

/** A failed API call: the contract error code when the body had one, else a code from the client. */
export class ApiFailure extends Error {
  readonly status: number
  readonly code: ErrorCode | 'network' | 'timeout' | 'unexpected'
  /** quota_exceeded: the daily limit of the caller's tier */
  readonly limit: number | null
  /** quota_exceeded: the reset time, Unix epoch seconds */
  readonly resetAt: number | null
  /** the Retry-After header, in seconds */
  readonly retryAfter: number | null

  constructor(
    status: number,
    code: ApiFailure['code'],
    message: string,
    extra: { limit?: number | null; resetAt?: number | null; retryAfter?: number | null } = {},
  ) {
    super(message)
    this.status = status
    this.code = code
    this.limit = extra.limit ?? null
    this.resetAt = extra.resetAt ?? null
    this.retryAfter = extra.retryAfter ?? null
  }
}

export async function failure(res: Response): Promise<ApiFailure> {
  const after = retryAfterMs(res)
  const retryAfter = after == null ? null : after / 1000
  try {
    const body = (await res.json()) as Partial<ErrorBody>
    const e = body.error
    if (e?.code) {
      if (e.code === 'unauthorized') reportTokenRefused()
      return new ApiFailure(res.status, e.code, e.message, {
        limit: e.limit ?? null,
        resetAt: e.reset_at ?? null,
        retryAfter,
      })
    }
  } catch {
    // no JSON body (for example an empty 404, or a proxy page)
  }
  return new ApiFailure(res.status, 'unexpected', `HTTP ${res.status}`, { retryAfter })
}

const networkFailure = () => new ApiFailure(0, 'network', 'The search service did not answer.')

async function send(input: string, init: RequestInit = {}): Promise<Response> {
  let token: string | null
  try {
    token = await accessToken()
  } catch {
    // signed in, but no token now (refresh failed, or the broker refused it): never anonymous
    throw new ApiFailure(401, 'unauthorized', 'Your sign-in has expired. Sign in again.')
  }
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  try {
    return await fetch(input, { ...init, headers })
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    throw networkFailure()
  }
}

const jobDeps = {
  get: (jobId: string, signal?: AbortSignal) => send(`${API}/jobs/${jobId}`, { signal }),
  failure,
  jobError: (e: { code: ErrorCode; message: string }) => new ApiFailure(500, e.code, e.message),
  network: networkFailure,
  timeout: () => new ApiFailure(0, 'timeout', `No answer after ${JOB_TIME_CAP_MS / 1000} s.`),
}

export interface CallOptions {
  signal?: AbortSignal
  /** each job status while the client waits for a 202 job */
  onStatus?: (s: JobStatus) => void
}

export async function search(req: PublicSearchRequest, opts: CallOptions = {}): Promise<SearchResponse> {
  const startedAt = Date.now()
  const res = await send(`${API}/search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
    signal: opts.signal,
  })
  return settle<SearchResponse>(res, jobDeps, { ...opts, startedAt })
}

export async function overlay(
  requestId: string,
  docId: string,
  page: number,
  opts: CallOptions = {},
): Promise<Overlay> {
  const startedAt = Date.now()
  const res = await send(`${API}/overlay/${requestId}/${docId}/${page}`, { signal: opts.signal })
  return settle<Overlay>(res, jobDeps, { ...opts, startedAt })
}

/** GET /api/health: the home search state and the caller's tier, limits and use today. */
export async function health(signal?: AbortSignal): Promise<BrokerHealth> {
  const res = await send(`${API}/health`, { signal })
  if (!res.ok) throw await failure(res)
  return (await res.json()) as BrokerHealth
}

/**
 * Why a page image did not load: one GET of the same URL that does not follow the redirect.
 * A 302 (an opaque redirect here) means the image is there now; else the error body. Sent
 * without the token, as the <img> was (Option A: page views count on the anonymous key).
 */
export async function pageProbe(src: string): Promise<ApiFailure | null> {
  try {
    const res = await fetch(src, { redirect: 'manual' })
    if (res.type === 'opaqueredirect' || res.ok) return null
    return await failure(res)
  } catch {
    return networkFailure()
  }
}

/** Page image widths the API serves. */
export type PageWidth = 256 | 512 | 1024

export function pageUrl(docId: string, page: number, width: PageWidth): string {
  return `${API}/page/${docId}/${page}?w=${width}`
}
