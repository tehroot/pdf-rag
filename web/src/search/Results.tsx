import { useWindowVirtualizer } from '@tanstack/react-virtual'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Hit } from '../api/types'
import { columnsFor, MIN_CARD } from './grid'
import { HitCard } from './HitCard'
import { HitRow } from './HitRow'
import { clearReturn, pendingReturn } from './returnTo'
import type { ResultView } from './useSearchUrl'
import styles from './Results.module.css'

/**
 * The result list or grid, virtualized against the page scroll, so up to 100 results (depth
 * 5–100) keep a small DOM; a thumbnail loads only when its row is mounted (and lazily).
 * The grid is virtualized by row: one virtual item = one row of cards.
 */
export function Results(props: {
  hits: Hit[]
  view: ResultView
  requestId: string
  query: string
  activeRank: number | null
  onActive: (rank: number | null) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [top, setTop] = useState(0)
  // A return from a page view (returnTo.ts): the list starts at the scroll position of the click.
  // The virtualizer scrolls the window to its first offset when it mounts, so the position must
  // be its initialOffset; a scrollTo before that is undone.
  const [startAt] = useState(pendingReturn)
  useLayoutEffect(() => clearReturn(), [])

  // The box's page offset (the virtualizer's scroll margin) moves when content above it changes:
  // a new result (warnings), the view switch, or a new width.
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const t = el.getBoundingClientRect().top + window.scrollY
    setTop((prev) => (Math.abs(t - prev) > 0.5 ? t : prev))
  }, [props.hits, props.view, width])

  useEffect(() => {
    const el = box.current
    if (!el || typeof ResizeObserver === 'undefined') return
    setWidth(el.clientWidth)
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const cols = props.view === 'grid' ? columnsFor(width || MIN_CARD) : 1
  const n = props.hits.length
  // react-virtual returns functions the React Compiler cannot memoize; this app does not use the compiler.
  // oxlint-disable-next-line react/incompatible-library
  const v = useWindowVirtualizer({
    count: Math.ceil(n / cols),
    estimateSize: () => (props.view === 'grid' ? 300 : 150),
    overscan: 4,
    scrollMargin: top,
    initialOffset: () => startAt ?? window.scrollY,
  })

  useEffect(() => v.measure(), [v, props.view, cols])

  const place = (start: number) =>
    ({
      position: 'absolute',
      top: 0,
      left: 0,
      width: '100%',
      transform: `translateY(${start - v.options.scrollMargin}px)`,
    }) as const

  return (
    <div ref={box}>
      {props.view === 'list' ? (
        <ol className={styles.list} style={{ height: v.getTotalSize() }}>
          {v.getVirtualItems().map((it) => {
            const h = props.hits[it.index]
            if (!h) return null
            return (
              <HitRow
                key={`${h.doc_id}:${h.page}:${h.rank}`}
                ref={v.measureElement}
                dataIndex={it.index}
                style={place(it.start)}
                setSize={n}
                hit={h}
                requestId={props.requestId}
                query={props.query}
                active={h.rank === props.activeRank}
                onActive={props.onActive}
              />
            )
          })}
        </ol>
      ) : (
        <div role="list" className={styles.grid} style={{ height: v.getTotalSize() }}>
          {v.getVirtualItems().map((it) => (
            <div
              key={it.key}
              role="presentation"
              ref={v.measureElement}
              data-index={it.index}
              className={styles.gridRow}
              style={{ ...place(it.start), gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
            >
              {props.hits.slice(it.index * cols, it.index * cols + cols).map((h) => (
                <HitCard
                  key={`${h.doc_id}:${h.page}:${h.rank}`}
                  hit={h}
                  requestId={props.requestId}
                  query={props.query}
                  active={h.rank === props.activeRank}
                  onActive={props.onActive}
                  setSize={n}
                />
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
