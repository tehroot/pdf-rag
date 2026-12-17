import { useCallback, useRef, useState, type ReactNode } from 'react'

/**
 * Mounts its children only when the box comes near the viewport, and keeps them after that: a
 * long list then loads only the images that a person can see. With no IntersectionObserver
 * (old browsers, jsdom) it mounts at once.
 */
export function LazyMount(props: { children: ReactNode; className?: string; margin?: string }) {
  const [shown, setShown] = useState(() => typeof IntersectionObserver === 'undefined')
  const observer = useRef<IntersectionObserver | null>(null)
  const margin = props.margin ?? '400px'
  const box = useCallback(
    (el: HTMLDivElement | null) => {
      observer.current?.disconnect()
      if (!el || typeof IntersectionObserver === 'undefined') return
      observer.current = new IntersectionObserver(
        (entries) => {
          if (entries.some((e) => e.isIntersecting)) {
            setShown(true)
            observer.current?.disconnect()
          }
        },
        { rootMargin: margin },
      )
      observer.current.observe(el)
    },
    [margin],
  )
  return (
    <div ref={shown ? undefined : box} className={props.className}>
      {shown ? props.children : null}
    </div>
  )
}
