import { describe, expect, it } from 'vitest'
import { ApiFailure, failure } from '../src/api/client'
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
})
