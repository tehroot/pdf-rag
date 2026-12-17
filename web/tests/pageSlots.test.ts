import { describe, expect, it } from 'vitest'
import { PAGE_PARALLEL, PAGE_START_INTERVAL_MS, PageSlots, type Timers } from '../src/api/pageSlots'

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
    const s = new PageSlots(4, 20_000, fakeTimers().timers, 0)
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
    const s = new PageSlots(1, 20_000, fakeTimers().timers, 0)
    const got: string[] = []
    const first = s.request(() => got.push('t1'))
    s.request(() => got.push('t2'))
    s.request(() => got.push('page'), 1)
    first()
    expect(got).toEqual(['t1', 'page'])
  })

  it('a waiting request that is cancelled (scrolled away) leaves the queue', () => {
    const s = new PageSlots(1, 20_000, fakeTimers().timers, 0)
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
    const s = new PageSlots(1, 20_000, t.timers, 0)
    const got: number[] = []
    s.request(() => got.push(1))
    s.request(() => got.push(2))
    expect(got).toEqual([1])
    t.fireAll()
    expect(got).toEqual([1, 2])
    expect(s.inFlight).toBe(1)
  })

  // the cases above use no pacing (interval 0); these use the real interval with a fake clock

  /** A fake clock with timers that fire when the clock passes their time. */
  function clock() {
    let now = 0
    let id = 0
    const due = new Map<number, { at: number; f: () => void }>()
    const timers: Timers = {
      set: (f, ms) => {
        due.set(++id, { at: now + ms, f })
        return id
      },
      clear: (t) => void due.delete(t as number),
    }
    const advance = (ms: number) => {
      const end = now + ms
      for (;;) {
        const next = [...due.entries()].sort((a, b) => a[1].at - b[1].at)[0]
        if (!next || next[1].at > end) break
        due.delete(next[0])
        now = next[1].at
        next[1].f()
      }
      now = end
    }
    return { timers, advance, now: () => now }
  }

  it('paces the starts: at most one per second, the first at once', () => {
    const c = clock()
    const s = new PageSlots(4, 20_000, c.timers, 1000, c.now)
    const got: [number, number][] = []
    for (const n of [1, 2, 3]) s.request(() => got.push([n, c.now()]))
    expect(got).toEqual([[1, 0]])
    c.advance(999)
    expect(got).toHaveLength(1)
    c.advance(1)
    c.advance(1000)
    expect(got).toEqual([
      [1, 0],
      [2, 1000],
      [3, 2000],
    ])
  })

  it('keeps the limit of 4 in flight: a slow request holds its slot past the interval', () => {
    const c = clock()
    const s = new PageSlots(4, 20_000, c.timers, 1000, c.now)
    const got: number[] = []
    const rel = [1, 2, 3, 4, 5, 6].map((n) => s.request(() => got.push(n)))
    c.advance(10_000)
    expect(got).toEqual([1, 2, 3, 4])
    rel[0]?.()
    expect(got).toEqual([1, 2, 3, 4, 5]) // the interval is long over: at once
  })

  it('a request after a quiet time starts at once; the page view still goes first', () => {
    const c = clock()
    const s = new PageSlots(4, 20_000, c.timers, 1000, c.now)
    const got: string[] = []
    s.request(() => got.push('t1'))
    s.request(() => got.push('t2'))
    s.request(() => got.push('page'), 1)
    c.advance(1000)
    expect(got).toEqual(['t1', 'page'])
    c.advance(5000)
    expect(got).toEqual(['t1', 'page', 't2'])
    s.request(() => got.push('t3'))
    expect(got.at(-1)).toBe('t3')
  })

  it('a cancelled request does not use a start; the next waiter gets the time', () => {
    const c = clock()
    const s = new PageSlots(4, 20_000, c.timers, 1000, c.now)
    const got: number[] = []
    s.request(() => got.push(1))
    const r2 = s.request(() => got.push(2))
    s.request(() => got.push(3))
    r2()
    c.advance(1000)
    expect(got).toEqual([1, 3])
    expect(s.waiting).toBe(0)
  })
})

describe('the defaults (plan api-limits-v2 §6, L5)', () => {
  it('6 in flight, one start every 500 ms: 2 starts/s per tab, half of the 4/s page route', () => {
    expect(PAGE_PARALLEL).toBe(6)
    expect(PAGE_START_INTERVAL_MS).toBe(500)
    expect(1000 / PAGE_START_INTERVAL_MS).toBeLessThanOrEqual(4 / 2)
  })
})
