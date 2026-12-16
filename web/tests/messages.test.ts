import { describe, expect, it } from 'vitest'
import { ApiFailure } from '../src/api/client'
import { depthChoices, parseDepth } from '../src/search/depth'
import { busy, failureText, localTime } from '../src/search/messages'

const f = (code: ApiFailure['code'], extra = {}, message = 'contract text') =>
  new ApiFailure(503, code, message, extra)

describe('failure texts (5d §3)', () => {
  it('one text per broker code', () => {
    expect(failureText(f('unauthorized'))).toBe('Your sign-in has expired. Sign in again.')
    expect(failureText(f('home_offline'))).toBe('Search is offline right now. The map still works.')
    expect(failureText(f('busy', { retryAfter: 10 }))).toBe('The search service is busy. Try again in 10 s.')
    expect(failureText(f('busy'))).toBe('The search service is busy. Try again in a few seconds.')
    expect(failureText(f('timeout'))).toBe('The search takes longer than usual. Try again later.')
    expect(failureText(f('query_too_long', {}, 'The query is longer than 300 characters.'))).toBe(
      'The query is longer than 300 characters.',
    )
  })

  it('quota: the limit and the reset time in the local time zone; searches or page views', () => {
    const e = f('quota_exceeded', { limit: 250, resetAt: 1797465600 })
    expect(failureText(e)).toBe(
      `You used your 250 searches for today. The limit resets at ${localTime(1797465600)}.`,
    )
    expect(failureText(e, 'page')).toMatch(/^You used your 250 page views for today\./)
    expect(failureText(f('quota_exceeded', { retryAfter: 7200 }))).toBe(
      'You used your searches for today. The limit resets in 2 h.',
    )
  })
})

describe('result depth (top_k, URL k)', () => {
  it('offers all five values (DEPTH_MAX 100, contract draft 6)', () => {
    expect(depthChoices()).toEqual([5, 10, 25, 50, 100])
  })

  it('parses k: an offered value, else the largest offered value below it, else 5', () => {
    expect(parseDepth(null)).toBe(5)
    expect(parseDepth('10')).toBe(10)
    expect(parseDepth('50')).toBe(50)
    expect(parseDepth('30')).toBe(25)
    expect(parseDepth('200')).toBe(100)
    expect(parseDepth('7')).toBe(5)
    expect(parseDepth('x')).toBe(5)
    expect(parseDepth('1')).toBe(5)
  })
})

describe('busy answers (site-wide route limits)', () => {
  it('a throttled or busy answer is a busy state with a "try again" text', () => {
    const t = new ApiFailure(429, 'throttled', 'x')
    expect(busy(t)).toBe(true)
    expect(busy(new ApiFailure(503, 'busy', 'x'))).toBe(true)
    expect(busy(new ApiFailure(429, 'quota_exceeded', 'x'))).toBe(false)
    expect(failureText(t)).toBe('The search service is busy. Try again in a few seconds.')
  })
})
