import { describe, expect, it } from 'vitest'
import { ApiFailure, failure, throttleDelayMs } from '../src/api/client'
import { JOB_TIME_CAP_MS, settle, type JobDeps } from '../src/api/jobs'
import accepted from '../e2e/fixtures/job-accepted.json'
import queued from '../e2e/fixtures/job-queued.json'
import running from '../e2e/fixtures/job-running.json'
import done from '../e2e/fixtures/job-search-done.json'
import jobError from '../e2e/fixtures/job-error.json'
import quota from '../e2e/fixtures/error-quota.json'

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } })

/** A fake clock: sleep() moves it; the polls answer from a list. */
function deps(answers: (() => Response)[]) {
  let t = 0
  const slept: number[] = []
  const gets: string[] = []
  const d: JobDeps = {
    get: async (id) => {
      gets.push(id)
      const a = answers.shift()
      if (!a) throw new TypeError('no more answers')
      return a()
    },
    failure,
    jobError: (e) => new ApiFailure(500, e.code, e.message),
    network: () => new ApiFailure(0, 'network', 'net'),
    timeout: () => new ApiFailure(0, 'timeout', 'cap'),
    now: () => t,
    sleep: async (ms) => {
      slept.push(ms)
      t += ms
    },
  }
  return { d, slept, gets }
}

describe('broker jobs: 200 or 202 + poll (5d)', () => {
  it('a 200 is the result, with no poll', async () => {
    const { d, gets } = deps([])
    expect(await settle(json(done.result), d, { startedAt: 0 })).toEqual(done.result)
    expect(gets).toEqual([])
  })

  it('a 202 polls every second until done; onStatus sees each status', async () => {
    const { d, slept, gets } = deps([() => json(queued), () => json(running), () => json(done)])
    const seen: string[] = []
    const r = await settle(json(accepted, 202, { 'Retry-After': '1' }), d, {
      startedAt: 0,
      onStatus: (s) => seen.push(s),
    })
    expect(r).toEqual(done.result)
    expect(seen).toEqual(['queued', 'queued', 'running'])
    expect(slept).toEqual([1000, 1000, 1000])
    expect(new Set(gets)).toEqual(new Set([accepted.job_id]))
  })

  it('a larger Retry-After on a poll is respected', async () => {
    const { d, slept } = deps([() => json(running, 200, { 'Retry-After': '3' }), () => json(done)])
    await settle(json(accepted, 202), d, { startedAt: 0 })
    expect(slept).toEqual([1000, 3000])
  })

  it('a job that ends with an error throws its contract code', async () => {
    const { d } = deps([() => json(jobError)])
    await expect(settle(json(accepted, 202), d, { startedAt: 0 })).rejects.toMatchObject({
      code: 'backend_unavailable',
    })
  })

  it('stops at the 120 s time cap', async () => {
    const answers = Array.from({ length: 200 }, () => () => json(running))
    const { d, gets } = deps(answers)
    await expect(settle(json(accepted, 202), d, { startedAt: 0 })).rejects.toMatchObject({ code: 'timeout' })
    expect(gets.length).toBeLessThanOrEqual(JOB_TIME_CAP_MS / 1000)
  })

  it('a network fault on a poll is retried 3 times, then fails', async () => {
    const boom = () => {
      throw new TypeError('down')
    }
    const ok = deps([boom, boom, () => json(done)])
    expect(await settle(json(accepted, 202), ok.d, { startedAt: 0 })).toEqual(done.result)
    const bad = deps([boom, boom, boom, boom])
    await expect(settle(json(accepted, 202), bad.d, { startedAt: 0 })).rejects.toMatchObject({
      code: 'network',
    })
  })

  it('an abort stops the wait', async () => {
    const c = new AbortController()
    const { d } = deps([])
    d.sleep = undefined // the real sleep, which listens to the signal
    const p = settle(json(accepted, 202), d, { startedAt: Date.now(), signal: c.signal })
    c.abort()
    await expect(p).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('a refused first answer is the contract error with its quota fields', async () => {
    const { d } = deps([])
    const e = (await settle(json(quota, 429, { 'Retry-After': '3600' }), d, { startedAt: 0 }).catch(
      (x: unknown) => x,
    )) as ApiFailure
    expect([e.code, e.status, e.limit, e.resetAt, e.retryAfter]).toEqual([
      'quota_exceeded',
      429,
      250,
      1797465600,
      3600,
    ])
  })

  it("API Gateway's 429 (no error code) is 'throttled', never the daily limit", async () => {
    const f = await failure(json({ message: 'Too Many Requests' }, 429))
    expect([f.code, f.status, f.retryAfter, f.limit]).toEqual(['throttled', 429, null, null])
    expect(throttleDelayMs(f, () => 0)).toBe(1000)
    expect(throttleDelayMs(f, () => 0.999)).toBe(1999)
    // the broker's quota answer keeps its contract code
    expect((await failure(json(quota, 429))).code).toBe('quota_exceeded')
  })

  it('a throttled poll is polled again after the retry wait, until the time cap only', async () => {
    const gw = () => json({ message: 'Too Many Requests' }, 429)
    const retryWait = (e: Error) => (e instanceof ApiFailure && e.code === 'throttled' ? 1500 : null)
    const ok = deps([gw, gw, gw, gw, gw, () => json(done)])
    const r = await settle(json(accepted, 202), { ...ok.d, retryWait }, { startedAt: 0 })
    expect(r).toEqual(done.result)
    expect(ok.slept).toEqual([1000, 1500, 1500, 1500, 1500, 1500])
    // a throttle that never ends stops at the 120 s cap, as a timeout
    const bad = deps(Array.from({ length: 200 }, () => gw))
    const e = (await settle(json(accepted, 202), { ...bad.d, retryWait }, { startedAt: 0 }).catch(
      (x: unknown) => x,
    )) as ApiFailure
    expect(e.code).toBe('timeout')
    // without retryWait (or for another error) the poll error is thrown at once
    const once = deps([() => json(quota, 429)])
    const q = (await settle(json(accepted, 202), { ...once.d, retryWait }, { startedAt: 0 }).catch(
      (x: unknown) => x,
    )) as ApiFailure
    expect(q.code).toBe('quota_exceeded')
  })
})
