import type { PointerEvent, RefObject } from 'react'
import { RATIO_DEFAULT, RATIO_MAX, RATIO_MIN, ratioFromKey, ratioFromPointer } from './split'
import styles from './SearchPage.module.css'

/**
 * The handle between the results and the map: drag it, or focus it and use the arrow keys
 * (Home / End for the ends); a double click resets it. A window splitter in ARIA terms.
 */
export function Splitter(props: {
  ratio: number
  onRatio: (r: number) => void
  box: RefObject<HTMLDivElement | null>
  controls: string
}) {
  function move(e: PointerEvent<HTMLDivElement>) {
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
    const r = props.box.current?.getBoundingClientRect()
    if (r) props.onRatio(ratioFromPointer(e.clientX, r.left, r.width))
  }
  const list = Math.round(props.ratio * 100)
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the results and the map"
      aria-controls={props.controls}
      aria-valuemin={Math.round(RATIO_MIN * 100)}
      aria-valuemax={Math.round(RATIO_MAX * 100)}
      aria-valuenow={list}
      aria-valuetext={`Results ${list} %, map ${100 - list} %`}
      tabIndex={0}
      className={styles.splitter}
      data-testid="splitter"
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId)
        e.preventDefault()
      }}
      onPointerMove={move}
      onPointerUp={(e) => e.currentTarget.releasePointerCapture(e.pointerId)}
      onDoubleClick={() => props.onRatio(RATIO_DEFAULT)}
      onKeyDown={(e) => {
        const next = ratioFromKey(props.ratio, e.key)
        if (next == null) return
        e.preventDefault()
        props.onRatio(next)
      }}
    />
  )
}
