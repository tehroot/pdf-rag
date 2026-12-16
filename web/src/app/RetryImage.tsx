import { useEffect, useRef, useState, type ImgHTMLAttributes } from 'react'

/** Retry delays: a busy page route (503) or a page fill in progress (P5: 503 + Retry-After 2). */
const RETRY_DELAYS_MS = [1000, 2000, 4000, 8000]

/**
 * An <img> that tries again when the load fails: a new element after each delay makes the
 * browser request the image again (a failed image is not cached). After the last retry it
 * gives up and calls onGiveUp. A new src starts again at attempt 0.
 */
export function RetryImage({
  src,
  onGiveUp,
  ...rest
}: Omit<ImgHTMLAttributes<HTMLImageElement>, 'onError' | 'src'> & { src: string; onGiveUp?: () => void }) {
  // the attempt belongs to one src; a different src counts from 0 without an effect
  const [state, setState] = useState({ src, attempt: 0 })
  const attempt = state.src === src ? state.attempt : 0
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
    },
    [src],
  )

  return (
    <img
      key={`${src}#${attempt}`}
      src={src}
      {...rest}
      data-attempt={attempt}
      onError={() => {
        const delay = RETRY_DELAYS_MS[attempt]
        if (delay == null) {
          onGiveUp?.()
          return
        }
        timer.current = setTimeout(() => setState({ src, attempt: attempt + 1 }), delay)
      }}
    />
  )
}
