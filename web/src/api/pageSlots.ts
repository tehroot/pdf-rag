/**
 * A limit on parallel page-image requests (GET /api/page/...). Each request that waits for a
 * page copy holds one broker Lambda execution, and the account allows only a few at once: a
 * grid of 100 thumbnails must not take them all (release check of web-v0.3.0, 2026-12-16).
 *
 * Starts are paced: at most one every PAGE_START_INTERVAL_MS, and at most PAGE_PARALLEL in
 * flight (a page copy can take seconds).
 *
 * An image asks for a slot and, when the slot is granted, loads with fetch (pageFetch). It gives
 * the slot back when that request ends, with an image or with an error, also when the image
 * unmounted first: the broker works on the request until it answers. An image that unmounts
 * while it still waits leaves the queue. A granted slot is freed after SLOT_TIMEOUT_MS in any
 * case, so a request that never ends cannot block the queue.
 */

/**
 * Page requests in flight at most, per browser tab. A new page holds its request for up to 2 s
 * (the broker's PAGE_WAIT_S, API limits v2): 2 starts/s × about 2.3 s ≈ 5 in flight, so 6.
 */
export const PAGE_PARALLEL = 6
/**
 * The shortest time between two page-request starts, per tab: 2 starts/s. The broker's page
 * route allows 4 requests/s site-wide (burst 8; plan api-limits-v2 §6): one tab uses half, so two
 * people at once still fit. Faster starts only collect 429s and waste requests (live check,
 * 2026-12-16, v1 limits: 166 refused against 56 served with no pacing).
 */
export const PAGE_START_INTERVAL_MS = 500
/** A granted slot is freed after this time even without a load or error event. */
export const SLOT_TIMEOUT_MS = 20_000

/** Frees the slot, or leaves the queue when the slot was not granted yet. Safe to call again. */
export type Release = () => void

/** setTimeout / clearTimeout, replaceable in tests. */
export interface Timers {
  set: (f: () => void, ms: number) => unknown
  clear: (t: unknown) => void
}

const realTimers: Timers = {
  set: (f, ms) => setTimeout(f, ms),
  clear: (t) => clearTimeout(t as ReturnType<typeof setTimeout>),
}

interface Waiter {
  grant: () => void
  priority: number
  seq: number
}

export class PageSlots {
  private active = 0
  private seq = 0
  private readonly queue: Waiter[] = []

  private readonly max: number
  private readonly timeoutMs: number
  private readonly timers: Timers
  private readonly intervalMs: number
  private readonly now: () => number
  /** when the last request started; the next starts intervalMs after it at the earliest */
  private lastStart = Number.NEGATIVE_INFINITY
  /** the timer that starts the next request when the interval is over; null = none set */
  private paceTimer: unknown = null

  constructor(
    max = PAGE_PARALLEL,
    timeoutMs = SLOT_TIMEOUT_MS,
    timers: Timers = realTimers,
    intervalMs = PAGE_START_INTERVAL_MS,
    now: () => number = Date.now,
  ) {
    this.max = max
    this.timeoutMs = timeoutMs
    this.timers = timers
    this.intervalMs = intervalMs
    this.now = now
  }

  /**
   * Ask for a slot. `onGrant` runs when the slot is free (at once when one is free now). A
   * higher priority goes first (the page view's large image); equal priorities in request order.
   */
  request(onGrant: () => void, priority = 0): Release {
    let state: 'waiting' | 'granted' | 'done' = 'waiting'
    let timer: unknown = null
    const waiter: Waiter = {
      priority,
      seq: this.seq++,
      grant: () => {
        state = 'granted'
        this.active++
        timer = this.timers.set(release, this.timeoutMs)
        onGrant()
      },
    }
    const release: Release = () => {
      if (state === 'waiting') {
        const i = this.queue.indexOf(waiter)
        if (i >= 0) this.queue.splice(i, 1)
      } else if (state === 'granted') {
        this.timers.clear(timer)
        this.active--
        this.next()
      }
      state = 'done'
    }
    this.queue.push(waiter)
    this.queue.sort((a, b) => b.priority - a.priority || a.seq - b.seq)
    this.next()
    return release
  }

  /** Requests in flight now (for tests). */
  get inFlight(): number {
    return this.active
  }

  /** Requests waiting for a slot now (for tests). */
  get waiting(): number {
    return this.queue.length
  }

  private next(): void {
    while (this.active < this.max && this.queue.length > 0) {
      const wait = this.lastStart + this.intervalMs - this.now()
      if (wait > 0) {
        // too soon after the last start: one timer starts the next request (if any is left)
        if (this.paceTimer == null) {
          this.paceTimer = this.timers.set(() => {
            this.paceTimer = null
            this.next()
          }, wait)
        }
        return
      }
      this.lastStart = this.now()
      ;(this.queue.shift() as Waiter).grant()
    }
  }
}

/** The one limiter of the app. */
export const pageSlots = new PageSlots()
