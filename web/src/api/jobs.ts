/**
 * Broker jobs (public-search-v2 §2): POST /api/search and GET /api/overlay/... answer 200 with
 * the result when the job ends within 12 s, else 202 JobAccepted. The client then polls
 * GET /api/jobs/{job_id} about every second (Retry-After when larger) until the job is done
 * or failed.
 *
 * There is no cancel route: a job that the client stops waiting for (a new query, the page
 * left, the time cap) still runs and still counts against the quota. The home worker drops
 * jobs older than 120 s, the same as the time cap here.
 */
import { useSyncExternalStore } from 'react'
import type { JobAccepted, JobStatus, JobView } from './types'

/** The client stops waiting after this time from the submit (the worker's drop time). */
export const JOB_TIME_CAP_MS = 120_000
const POLL_MS = 1000
/** A poll that fails on the network: retry after these delays, then give up. */
const POLL_NETWORK_RETRY_MS = [1000, 2000, 4000]

export interface JobDeps {
  /** GET /api/jobs/{id}, with the caller's token */
  get: (jobId: string, signal?: AbortSignal) => Promise<Response>
  /** turn a failed response into the error to throw */
  failure: (res: Response) => Promise<Error>
  /** the error of a job that ended with status error */
  jobError: (error: NonNullable<JobView['error']>) => Error
  /** the error for a network fault and for the time cap */
  network: () => Error
  timeout: () => Error
  /** the wait before a poll is repeated after this error, or null: not repeated (throw it) */
  retryWait?: (error: Error) => number | null
  now?: () => number
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>
}

export function retryAfterMs(res: Response): number | null {
  const v = res.headers.get('Retry-After')
  if (v == null) return null
  const s = Number(v)
  return Number.isFinite(s) && s >= 0 ? s * 1000 : null
}

function abortError(): DOMException {
  return new DOMException('The operation was aborted.', 'AbortError')
}

export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(abortError())
    const t = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(t)
      reject(abortError())
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

/**
 * The result of a job call: the first response's body when it is 200, else the polled job's
 * result. `onStatus` sees each job status (queued, running) while the client waits.
 */
export async function settle<T>(
  first: Response,
  deps: JobDeps,
  opts: { signal?: AbortSignal; startedAt: number; onStatus?: (s: JobStatus) => void },
): Promise<T> {
  if (first.status === 200) return (await first.json()) as T
  if (first.status !== 202) throw await deps.failure(first)
  const now = deps.now ?? Date.now
  const wait = deps.sleep ?? sleep
  const accepted = (await first.json()) as JobAccepted
  opts.onStatus?.(accepted.status)
  let delay = Math.max(POLL_MS, retryAfterMs(first) ?? 0)
  for (;;) {
    if (now() + delay - opts.startedAt > JOB_TIME_CAP_MS) throw deps.timeout()
    await wait(delay, opts.signal)
    const res = await pollOnce(accepted.job_id, deps, opts.signal, wait)
    if (!res.ok) {
      const error = await deps.failure(res)
      // a throttled poll (API Gateway 429, site-wide 1 poll/s): poll again after a short wait;
      // only the time cap ends it, so a busy minute does not fail a running job
      const again = deps.retryWait?.(error)
      if (again == null) throw error
      delay = again
      continue
    }
    const job = (await res.json()) as JobView
    if (job.status === 'done') return job.result as T
    if (job.status === 'error')
      throw deps.jobError(job.error ?? { code: 'internal', message: 'Internal error.' })
    opts.onStatus?.(job.status)
    delay = Math.max(POLL_MS, retryAfterMs(res) ?? 0)
  }
}

async function pollOnce(
  jobId: string,
  deps: JobDeps,
  signal: AbortSignal | undefined,
  wait: (ms: number, signal?: AbortSignal) => Promise<void>,
): Promise<Response> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await deps.get(jobId, signal)
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') throw e
      const d = POLL_NETWORK_RETRY_MS[attempt]
      if (d == null) throw deps.network()
      await wait(d, signal)
    }
  }
}

// ---- the status of the jobs that the UI waits for, by a key (for "Waiting in the queue") ----

const statuses = new Map<string, JobStatus>()
const listeners = new Set<() => void>()

export function setJobStatus(key: string, s: JobStatus | null): void {
  if (s == null) statuses.delete(key)
  else statuses.set(key, s)
  for (const l of listeners) l()
}

export function useJobStatus(key: string): JobStatus | null {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
    () => statuses.get(key) ?? null,
  )
}
