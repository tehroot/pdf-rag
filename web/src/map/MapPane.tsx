import type { OrthographicViewState } from '@deck.gl/core'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import type { SearchResponse } from '../api/types'
import { pickGeneration, useCurrentGeneration, useGeneration } from './data'
import { marksOf } from './marks'
import { MapView } from './MapView'
import { fitView, WORLD } from './view'
import styles from './MapView.module.css'

/** View in the URL (U1) as map-space center + zoom: ?mx=&my=&mz= */
function viewFromUrl(params: URLSearchParams): OrthographicViewState | null {
  const [x, y, z] = ['mx', 'my', 'mz'].map((k) => Number.parseFloat(params.get(k) ?? ''))
  if (![x, y, z].every((v) => Number.isFinite(v))) return null
  return { target: [(x as number) * WORLD, (y as number) * WORLD, 0], zoom: z as number }
}

export function MapPane(props: {
  full: boolean
  onFull: (full: boolean) => void
  response: SearchResponse | undefined
  activeRank: number | null
  onActiveRank: (rank: number | null) => void
  hitLink: (rank: number) => string | null
}) {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const current = useCurrentGeneration()
  const generation = pickGeneration(current.data ?? null, props.response?.map_generation)
  const gen = useGeneration(generation)
  const marks = useMemo(() => marksOf(props.response, generation), [props.response, generation])

  const [size, setSize] = useState<[number, number] | null>(null)
  const observer = useRef<ResizeObserver | null>(null)
  // A callback ref: the box appears only after the map files load.
  const box = useCallback((el: HTMLDivElement | null) => {
    observer.current?.disconnect()
    if (!el) return
    observer.current = new ResizeObserver(([e]) => e && setSize([e.contentRect.width, e.contentRect.height]))
    observer.current.observe(el)
  }, [])

  const [viewState, setViewState] = useState<OrthographicViewState | null>(() => viewFromUrl(params))
  // Each new result fits its marks (L4). A view from the URL survives the reload once: it is kept
  // for the first result (the one in the same URL), and the next search fits again.
  const keepUrlView = useRef(viewState != null)
  const fittedFor = useRef<string | null>(null)
  const resultKey = props.response?.request_id ?? 'none'
  useEffect(() => {
    if (!size || fittedFor.current === resultKey) return
    fittedFor.current = resultKey
    if (keepUrlView.current) {
      if (resultKey !== 'none' || !params.get('q')) keepUrlView.current = false
      return
    }
    setViewState(fitView(marks, size[0], size[1]))
  }, [size, resultKey, marks, params])

  // Keep the view in the URL, without a history entry per frame.
  useEffect(() => {
    if (!viewState) return
    const t = setTimeout(() => {
      const [x = WORLD / 2, y = WORLD / 2] = viewState.target ?? []
      const next = new URLSearchParams(params)
      next.set('mx', (x / WORLD).toFixed(5))
      next.set('my', (y / WORLD).toFixed(5))
      next.set('mz', (viewState.zoom as number).toFixed(2))
      if (next.toString() !== params.toString()) setParams(next, { replace: true })
    }, 400)
    return () => clearTimeout(t)
  }, [viewState, params, setParams])

  if (generation == null || gen.isError || (current.isError && !props.response?.map_generation)) return null

  const total = props.response?.hits.length ?? 0
  const notOnMap = total - marks.length
  return (
    <div className={styles.pane}>
      <div className={styles.bar}>
        <p className={styles.note} data-testid="not-on-map" hidden={notOnMap === 0}>
          {notOnMap === total
            ? 'These results are not on the map.'
            : `${notOnMap} of ${total} results are not on the map.`}
        </p>
        <button type="button" className={styles.expand} onClick={() => props.onFull(!props.full)}>
          {props.full ? (total > 0 ? 'Show results' : 'Exit full map') : 'Expand map'}
        </button>
      </div>
      <div ref={box} className={styles.box} aria-busy={!gen.data}>
        {gen.data && viewState && (
          <MapView
            generation={gen.data.meta.generation}
            zmax={gen.data.index.zmax}
            perShard={gen.data.meta.pages.per_shard}
            present={gen.data.present}
            marks={marks}
            activeRank={props.activeRank}
            onActiveRank={props.onActiveRank}
            onOpenMark={(rank) => {
              const to = props.hitLink(rank)
              if (to) navigate(to)
            }}
            onOpenPage={(docId, page) => navigate(`/page/${docId}/${page}`)}
            viewState={viewState}
            onViewState={setViewState}
          />
        )}
      </div>
    </div>
  )
}
