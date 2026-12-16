import { describe, expect, it } from 'vitest'
import { PageSlots, type Timers } from '../src/api/pageSlots'

/** Timers that run only when the test says so. */
function fakeTimers() {
  const pending = new Map<number, () => void>()
  let id = 0
  const timers: Timers = {
    set: (f) => {
      pending.set(++id, f)
      return id
    },
    clear: (t) => void pending.delete(t as number),
  }
  const fireAll = () => [...pending.values()].forEach((f) => f())
  return { timers, pending, fireAll }
}

describe('page-request slots (release check of web-v0.3.0)', () => {
  it('grants at most 4 at once; a release lets the next one in, in request order', () => {
    const s = new PageSlots(4, 20_000, fakeTimers().timers)
    const got: number[] = []
    const rel = [1, 2, 3, 4, 5, 6].map((n) => s.request(() => got.push(n)))
    expect(got).toEqual([1, 2, 3, 4])
    expect([s.inFlight, s.waiting]).toEqual([4, 2])
    rel[1]?.()
    expect(got).toEqual([1, 2, 3, 4, 5])
    rel[1]?.() // a second release changes nothing
    expect([s.inFlight, s.waiting]).toEqual([4, 1])
  })

  it('a higher priority (the page view) goes before the waiting thumbnails', () => {
    const s = new PageSlots(1, 20_000, fakeTimers().timers)
    const got: string[] = []
    const first = s.request(() => got.push('t1'))
    s.request(() => got.push('t2'))
    s.request(() => got.push('page'), 1)
    first()
    expect(got).toEqual(['t1', 'page'])
  })

  it('a waiting request that is cancelled (scrolled away) leaves the queue', () => {
    const s = new PageSlots(1, 20_000, fakeTimers().timers)
    const got: number[] = []
    const a = s.request(() => got.push(1))
    const b = s.request(() => got.push(2))
    s.request(() => got.push(3))
    b()
    a()
    expect(got).toEqual([1, 3])
    expect([s.inFlight, s.waiting]).toEqual([1, 0])
  })

  it('a granted slot with no load or error is freed after the timeout', () => {
    const t = fakeTimers()
    const s = new PageSlots(1, 20_000, t.timers)
    const got: number[] = []
    s.request(() => got.push(1))
    s.request(() => got.push(2))
    expect(got).toEqual([1])
    t.fireAll()
    expect(got).toEqual([1, 2])
    expect(s.inFlight).toBe(1)
  })
})
