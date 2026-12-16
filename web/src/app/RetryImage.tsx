import { useEffect, useRef, useState, type ImgHTMLAttributes, type ReactNode } from 'react'
import { ApiFailure, pageFetch } from '../api/client'
import { pageSlots } from '../api/pageSlots'
import { failureText } from '../search/messages'
import styles from './RetryImage.module.css'

/** Retry delays: a busy page route, or a page copy in progress (503 + Retry-After). */
const RETRY_DELAYS_MS = [1000, 2000, 4000, 8000]

/** Codes that a retry cannot change: stop and show the reason. */
const FINAL = new Set(['quota_exceeded', 'not_found', 'bad_request', 'unauthorized'])

function shortReason(f: ApiFailure | null): string {
  if (f?.code === 'quota_exceeded') return 'Daily page limit used'
  if (f?.code === 'not_found') return 'No image'
  if (f?.code === 'home_offline') return 'Search offline'
  return 'Image not loaded'
}

type Props = Omit<ImgHTMLAttributes<HTMLImageElement>, 'onError' | 'onLoad' | 'src' | 'loading'> & {
  src: string
  /** a higher priority gets a page-request slot first (the page view's large image) */
  priority?: number
  /** wraps the image (for example in a link); not the placeholder, which holds a button */
  wrap?: (img: ReactNode) => ReactNode
}

type Try = { src: string; attempt: number; failed: ApiFailure | null | false }

/**
 * A page image (GET /api/page/... → 302 to the S3 copy) that does not look broken when it
 * fails, and that respects the limit on parallel page requests (pageSlots).
 *
 * Each try waits for a slot, then loads the image with fetch and frees the slot when the
 * request ends: also when the image unmounts first (a scrolled-away thumbnail), because the
 * broker works on the request until it answers. The <img> then shows the final /pages/... URL
 * from the browser cache. A failed load gives the reason at once (no second request): a busy
 * route, a page copy in progress (503 + Retry-After) or API Gateway's throttle (429, no code)
 * is tried again after a delay; a code that a retry cannot change, or the last retry, shows a
 * placeholder with the reason and a Retry button. A new src starts again.
 */
export function RetryImage({ src, wrap, className, width, priority = 0, ...rest }: Props) {
  const [state, setState] = useState<Try>({ src, attempt: 0, failed: false })
  const current: Try = state.src === src ? state : { src, attempt: 0, failed: false }
  const attempt = current.attempt
  const key = `${src}#${attempt}`
  const failed = current.failed !== false
  // the try whose image is loaded, and its final URL
  const [shown, setShown] = useState<{ key: string; url: string } | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    if (failed) return
    let mounted = true
    let started = false
    const release = pageSlots.request(() => {
      started = true
      void pageFetch(src).then((r) => {
        release()
        if (!mounted) return
        if (!(r instanceof ApiFailure)) return setShown({ key, url: r.url })
        if (FINAL.has(r.code)) return setState({ src, attempt, failed: r })
        const delay = RETRY_DELAYS_MS[attempt]
        if (delay == null) return setState({ src, attempt, failed: r })
        // API Gateway's throttle: jitter, so many images do not retry at the same moment
        const jitter = r.code === 'throttled' ? Math.floor(Math.random() * 1000) : 0
        const wait = Math.max(delay, (r.retryAfter ?? 0) * 1000) + jitter
        timer.current = setTimeout(() => setState({ src, attempt: attempt + 1, failed: false }), wait)
      })
    }, priority)
    return () => {
      mounted = false
      // still in the queue: leave it. Loading: the fetch frees the slot when the request ends.
      if (!started) release()
      if (timer.current) clearTimeout(timer.current)
    }
  }, [key, src, attempt, failed, priority])

  if (current.failed !== false) {
    const f = current.failed
    return (
      <span
        className={`${styles.failed} ${className ?? ''}`}
        style={width != null ? { width } : undefined}
        title={f ? failureText(f, 'page') : 'The page image did not load.'}
        data-testid="image-failed"
      >
        <span>{shortReason(f)}</span>
        <button
          type="button"
          className={styles.retry}
          onClick={() => setState({ src, attempt: 0, failed: false })}
        >
          Retry
        </button>
      </span>
    )
  }

  if (shown?.key !== key) {
    const box = (
      <span
        className={`${styles.waiting} ${className ?? ''}`}
        style={width != null ? { width } : undefined}
        aria-hidden
        data-testid="image-waiting"
      />
    )
    return wrap ? wrap(box) : box
  }

  const img = (
    <img
      key={key}
      src={shown.url}
      className={className}
      width={width}
      {...rest}
      data-attempt={attempt}
      // the bytes were fetched; a decode error here is rare: try again like a failed load
      onError={() => setState({ src, attempt: attempt + 1, failed: false })}
    />
  )
  return wrap ? wrap(img) : img
}
