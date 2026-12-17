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
  readonly code: ErrorCode | 'network' | 'timeout' | 'throttled' | 'unexpected'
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
      if (e.code === 'rate_limited') pauseApi(retryAfter ?? RATE_LIMIT_PAUSE_S)
      return new ApiFailure(res.status, e.code, e.message, {
        limit: e.limit ?? null,
        resetAt: e.reset_at ?? null,
        retryAfter,
      })
    }
  } catch {
    // no JSON body (for example an empty 404, or a proxy page)
  }
  // API Gateway's own throttle: {"message":"Too Many Requests"}, no error.code, no Retry-After.
  // The request never reached the broker, so it used no quota: a short retry is safe.
  if (res.status === 429)
    return new ApiFailure(429, 'throttled', 'Too many requests at this moment.', { retryAfter })
  return new ApiFailure(res.status, 'unexpected', `HTTP ${res.status}`, { retryAfter })
}

/** The wait before a retry of a throttled request: Retry-After or 1 s, plus up to 1 s of jitter. */
export function throttleDelayMs(f: ApiFailure, random: () => number = Math.random): number {
  return (f.retryAfter ?? 1) * 1000 + Math.floor(random() * 1000)
}

const networkFailure = () => new ApiFailure(0, 'network', 'The search service did not answer.')

/**
 * 429 rate_limited (plan waf-rate-limit-v1): the site's WAF rate rules on /api/* block an address
 * while its requests of the last 5 minutes (the Pro plan's only window), the blocked ones too, are
 * over the limit. So after one rate_limited answer this tab sends NO /api/ request until
 * Retry-After (a fixed 310 s; the default if the header is missing) has passed;
 * a request in that time gets the same answer from here, without the network. /pages/ and /map/
 * are not covered: cached page copies and the map still load.
 */
export const RATE_LIMIT_PAUSE_S = 310
let pausedUntil = 0

export function pauseApi(seconds: number, now = Date.now()): void {
  pausedUntil = Math.max(pausedUntil, now + seconds * 1000)
}

/** Seconds left of the pause (rounded up), or 0. */
export function apiPauseLeft(now = Date.now()): number {
  return Math.max(0, Math.ceil((pausedUntil - now) / 1000))
}

/** For tests. */
export function resetApiPause(): void {
  pausedUntil = 0
}

/** The answer of a request that the pause holds back: the same body as the WAF's. */
function pausedResponse(left: number): Response {
  return new Response(
    JSON.stringify({
      error: { code: 'rate_limited', message: 'Too many requests from your address. Wait and try again.' },
    }),
    { status: 429, headers: { 'Content-Type': 'application/json', 'Retry-After': String(left) } },
  )
}

async function send(input: string, init: RequestInit = {}): Promise<Response> {
  const left = apiPauseLeft()
  if (left > 0) return pausedResponse(left)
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
  // a throttled poll: again after a short wait. rate_limited: stop and show it; the pause (310 s
  // with the WAF's 5-minute window) is longer than the job time cap, so waiting would only end in
  // "takes longer than usual"
  retryWait: (e: Error) => (e instanceof ApiFailure && e.code === 'throttled' ? throttleDelayMs(e) : null),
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
 * Load a page image (GET /api/page/... → 302 → the immutable /pages/... copy) and read its body,
 * so that the browser cache holds it. Returns the final URL for the <img>, or why it failed. The
 * caller holds a page-request slot until this ends (pageSlots): the broker works on the request
 * until it answers, even when the person scrolls the thumbnail away.
 */
export async function pageFetch(src: string): Promise<{ url: string } | ApiFailure> {
  const left = apiPauseLeft()
  if (left > 0) return failure(pausedResponse(left))
  try {
    const res = await fetch(src)
    if (!res.ok) return await failure(res)
    await res.blob()
    return { url: res.url || src }
  } catch {
    return networkFailure()
  }
}

/** Page image widths the API serves. */
export type PageWidth = 256 | 512 | 1024

export function pageUrl(docId: string, page: number, width: PageWidth): string {
  return `${API}/page/${docId}/${page}?w=${width}`
}

/**
 * The immutable copy of a page image (`/pages/<doc>/<page>/<w>.png`, CloudFront → S3) for a
 * broker page URL from pageUrl(), or null for any other URL (plan page-direct-v1).
 */
export function pageCopyUrl(src: string): string | null {
  const m = /^\/api\/page\/([0-9a-f-]{36})\/([1-9][0-9]{0,5})\?w=(256|512|1024)$/.exec(src)
  return m ? `/pages/${m[1]}/${m[2]}/${m[3]}.png` : null
}

/**
 * Load the copy directly, with no broker call (plan page-direct-v1): the final URL, or null when
 * there is no usable copy (403 or 404 while the copy does not exist yet, any other status, a
 * network fault, or a body that is not an image, such as an HTML fallback page). On null the
 * caller uses the broker path (pageFetch with a page-request slot).
 */
export async function pageCopyFetch(url: string): Promise<{ url: string } | ApiFailure | null> {
  try {
    const res = await fetch(url)
    // a 429 (not expected: the rate rules cover /api/* only) is never answered with a broker call
    if (res.status === 429) return failure(res)
    if (!res.ok || !(res.headers.get('content-type') ?? '').startsWith('image/')) return null
    await res.blob()
    return { url: res.url || url }
  } catch {
    return null
  }
}
