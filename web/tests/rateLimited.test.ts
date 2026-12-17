import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiFailure,
  apiPauseLeft,
  failure,
  pageCopyFetch,
  pageFetch,
  pauseApi,
  resetApiPause,
  search,
} from '../src/api/client'
import { busy, failureText, waitText } from '../src/search/messages'

// The WAF's answer (plan waf-rate-limit-v1 §4): 429, JSON, Retry-After 310 (5-minute window).
const waf = () =>
  new Response(
    JSON.stringify({
      error: { code: 'rate_limited', message: 'Too many requests from your address. Wait and try again.' },
    }),
    { status: 429, headers: { 'Content-Type': 'application/json', 'Retry-After': '310' } },
  )

afterEach(() => {
  vi.unstubAllGlobals()
  resetApiPause()
})

describe('429 rate_limited (the WAF rate rules on /api/*)', () => {
  it('is its own code with the Retry-After, and pauses the API of this tab', async () => {
    const f = await failure(waf())
    expect([f.status, f.code, f.retryAfter]).toEqual([429, 'rate_limited', 310])
    expect(apiPauseLeft()).toBeGreaterThanOrEqual(309)
    expect(busy(f)).toBe(true)
    expect(failureText(f)).toBe('You sent many requests in a short time. Try again in about 6 min.')
  })

  it("API Gateway's 429 with no code stays 'throttled' and pauses nothing", async () => {
    const f = await failure(new Response('{"message":"Too Many Requests"}', { status: 429 }))
    expect(f.code).toBe('throttled')
    expect(apiPauseLeft()).toBe(0)
  })

  it('during the pause a search and a page request send nothing and fail with the time left', async () => {
    const fetchMock = vi.fn(async () => waf())
    vi.stubGlobal('fetch', fetchMock)
    await expect(search({ query: 'radar' })).rejects.toMatchObject({ code: 'rate_limited' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await expect(search({ query: 'radar' })).rejects.toMatchObject({ code: 'rate_limited' })
    const page = await pageFetch('/api/page/6f1c0c3e-1111-5222-8333-444455556666/4?w=256')
    expect(page).toBeInstanceOf(ApiFailure)
    expect((page as ApiFailure).retryAfter).toBeGreaterThanOrEqual(309)
    expect(fetchMock).toHaveBeenCalledTimes(1) // only the first request went out
  })

  it('after the pause, requests go out again', async () => {
    pauseApi(70, Date.now() - 71_000)
    expect(apiPauseLeft()).toBe(0)
    const fetchMock = vi.fn(async () => new Response(null, { status: 404 }))
    vi.stubGlobal('fetch', fetchMock)
    await pageFetch('/api/page/6f1c0c3e-1111-5222-8333-444455556666/4?w=256')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('a 429 on a page copy is a failure to wait on, never a broker fallback', async () => {
    vi.stubGlobal('fetch', async () => waf())
    const r = await pageCopyFetch('/pages/6f1c0c3e-1111-5222-8333-444455556666/4/256.png')
    expect(r).toBeInstanceOf(ApiFailure)
    expect((r as ApiFailure).code).toBe('rate_limited')
  })
})

describe('the wait text', () => {
  it('seconds below 90 s, whole minutes rounded up above', () => {
    expect(waitText(3)).toBe('3 s')
    expect(waitText(89)).toBe('89 s')
    expect(waitText(90)).toBe('2 min')
    expect(waitText(310)).toBe('6 min')
    expect(waitText(300)).toBe('5 min')
    expect(waitText(null)).toBe('6 min')
  })
})

describe('a job poll that gets rate_limited', () => {
  it('stops at once with rate_limited (no 310 s wait into the 120 s job cap)', async () => {
    let n = 0
    vi.stubGlobal('fetch', async (url: string) =>
      n++ === 0 && url === '/api/search'
        ? new Response(JSON.stringify({ job_id: '0193f6a2-7b5c-7d3e-9f10-0000000000aa', status: 'queued' }), {
            status: 202,
            headers: { 'Content-Type': 'application/json' },
          })
        : waf(),
    )
    const t0 = Date.now()
    await expect(search({ query: 'radar' })).rejects.toMatchObject({ code: 'rate_limited' })
    expect(Date.now() - t0).toBeLessThan(5000) // one poll interval, then the stop
  })
})
