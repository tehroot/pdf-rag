import { useEffect, useRef, useState, type ImgHTMLAttributes, type ReactNode } from 'react'
import { ApiFailure, pageProbe } from '../api/client'
import { failureText } from '../search/messages'
import styles from './RetryImage.module.css'

/** Retry delays: a busy page route, or a page copy in progress (503 + Retry-After 2). */
const RETRY_DELAYS_MS = [1000, 2000, 4000, 8000]

/** Codes that a retry cannot change: stop and show the reason. */
const FINAL = new Set(['quota_exceeded', 'not_found', 'bad_request', 'unauthorized'])

function shortReason(f: ApiFailure | null): string {
  if (f?.code === 'quota_exceeded') return 'Daily page limit used'
  if (f?.code === 'not_found') return 'No image'
  if (f?.code === 'home_offline') return 'Search offline'
  return 'Image not loaded'
}

type Props = Omit<ImgHTMLAttributes<HTMLImageElement>, 'onError' | 'src'> & {
  src: string
  /** wraps the image (for example in a link); not the placeholder, which holds a button */
  wrap?: (img: ReactNode) => ReactNode
}

/**
 * A page image (GET /api/page/... → 302 to the S3 copy) that does not look broken when it
 * fails. On an error it asks the same URL why (pageProbe): a 302 now or a 503 busy is tried
 * again after a delay (the Retry-After when larger); a code that a retry cannot change, or the
 * last retry, shows a placeholder with the reason and a Retry button. A new src starts again.
 */
export function RetryImage({ src, wrap, className, width, ...rest }: Props) {
  const [state, setState] = useState<{ src: string; attempt: number; failed: ApiFailure | null | false }>({
    src,
    attempt: 0,
    failed: false,
  })
  const current = state.src === src ? state : { src, attempt: 0, failed: false as const }
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const live = useRef(true)

  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
      if (timer.current) clearTimeout(timer.current)
    }
  }, [src])

  const onError = async () => {
    const attempt = current.attempt
    const why = await pageProbe(src)
    if (!live.current) return
    if (why && FINAL.has(why.code)) return setState({ src, attempt, failed: why })
    const delay = RETRY_DELAYS_MS[attempt]
    if (delay == null) return setState({ src, attempt, failed: why })
    const wait = why == null ? 0 : Math.max(delay, (why.retryAfter ?? 0) * 1000)
    timer.current = setTimeout(() => setState({ src, attempt: attempt + 1, failed: false }), wait)
  }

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

  const img = (
    <img
      key={`${src}#${current.attempt}`}
      src={src}
      className={className}
      width={width}
      {...rest}
      data-attempt={current.attempt}
      onError={() => void onError()}
    />
  )
  return wrap ? wrap(img) : img
}
