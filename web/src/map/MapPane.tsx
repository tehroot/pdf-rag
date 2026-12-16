import type { OrthographicViewState } from '@deck.gl/core'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import type { SearchResponse } from '../api/types'
import {
  pageOf,
  pickGeneration,
  topicLabel,
  useCurrentGeneration,
  useDocPath,
  useDocTable,
  useGeneration,
  usePageEntry,
  useRelations,
} from './data'
import { parseSelection, withSelection, type Selection } from './selection'
import { SelectionCard } from './SelectionCard'
import { parseTopicFilter, withTopicFilter } from './topicFilter'
import { TopicsPanel } from './TopicsPanel'
import { hitName, matchLabel } from '../search/labels'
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

  // ---- selection (M7 step 1) -------------------------------------------------------------
  const selection = parseSelection(params)
  const selPage = selection?.kind === 'page' ? selection : null
  const selHit =
    selection?.kind === 'hit' ? (props.response?.hits.find((h) => h.rank === selection.rank) ?? null) : null
  const perShard = gen.data?.meta.pages.per_shard ?? 4096
  const entry = usePageEntry(gen.data ? generation : null, selPage?.pageIndex ?? null, perShard)
  const docs = useDocTable(generation, selPage != null && gen.data != null)
  // keyed on numbers: the parsed selection is a new object on every render
  const selX = selPage?.x ?? null
  const selY = selPage?.y ?? null
  const ring = useMemo(() => {
    if (selX != null && selY != null) return { x: selX, y: selY }
    const m = selHit ? marks.find((k) => k.rank === selHit.rank) : undefined
    return m ? { x: m.x, y: m.y } : null
  }, [selX, selY, selHit, marks])

  // kind 2: the selected document's path, when this generation has docpaths (relations.json)
  const relations = useRelations(gen.data ? generation : null)
  const hasPaths = relations.data?.files.docpaths != null
  const selDocId = selPage ? (entry.data?.docId ?? null) : (selHit?.doc_id ?? null)
  const docPath = useDocPath(generation, selDocId, hasPaths)
  const pathLine =
    hasPaths && selDocId
      ? docPath.path
        ? `Document: ${docPath.path.length} ${docPath.path.length === 1 ? 'page' : 'pages'} on the map`
        : docPath.isPending
          ? 'Document: loading its pages…'
          : 'Document: not on the map'
      : null

  // ---- topic interest filter (M7 step 1b) ------------------------------------------------
  const topicFilter = parseTopicFilter(params)
  const [topicsOpen, setTopicsOpen] = useState(topicFilter.chosen != null)

  const select = (s: Selection | null) => setParams(withSelection(params, s), { replace: true })

  async function openSelection(s: Selection | null = selection) {
    if (s?.kind === 'hit') {
      const to = props.hitLink(s.rank)
      if (to) navigate(to)
    } else if (s?.kind === 'page' && generation) {
      const e =
        entry.data && selPage?.pageIndex === s.pageIndex
          ? entry.data
          : await pageOf(generation, s.pageIndex, perShard)
      if (e) navigate(`/page/${e.docId}/${e.page}`)
    }
  }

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
        <button
          type="button"
          className={styles.expand}
          aria-expanded={topicsOpen}
          onClick={() => setTopicsOpen(!topicsOpen)}
        >
          {topicFilter.chosen != null ? `Topics (${topicFilter.chosen.length})` : 'Topics'}
        </button>
        <button type="button" className={styles.expand} onClick={() => props.onFull(!props.full)}>
          {props.full ? (total > 0 ? 'Show results' : 'Exit full map') : 'Expand map'}
        </button>
      </div>
      <div ref={box} className={styles.box} aria-busy={!gen.data}>
        {gen.data && viewState && (
          <MapView
            generation={gen.data.meta.generation}
            zmax={gen.data.index.zmax}
            present={gen.data.present}
            marks={marks}
            activeRank={props.activeRank ?? (selection?.kind === 'hit' ? selection.rank : null)}
            onActiveRank={props.onActiveRank}
            ring={ring}
            chosenTopics={topicFilter.chosen}
            path={hasPaths ? docPath.path : null}
            onSelectPage={(s, open) => {
              const next: Selection = { kind: 'page', ...s }
              select(next)
              if (open) void openSelection(next)
            }}
            onSelectMark={(rank, open) => {
              const next: Selection = { kind: 'hit', rank }
              select(next)
              if (open) void openSelection(next)
            }}
            onClear={() => selection && select(null)}
            onOpen={() => void openSelection()}
            labelOf={(t) => topicLabel(gen.data?.meta, t)}
            viewState={viewState}
            onViewState={setViewState}
          />
        )}
        {gen.data && topicsOpen && (
          <TopicsPanel
            meta={gen.data.meta}
            filter={topicFilter}
            onChange={(f) => setParams(withTopicFilter(params, f), { replace: true })}
            onClose={() => setTopicsOpen(false)}
          />
        )}
        {gen.data && selPage && (
          <SelectionCard
            title={
              entry.data
                ? `${docs.data?.accession(entry.data.docId) ?? 'Untitled document'}, page ${entry.data.page}`
                : 'Selected page'
            }
            lines={[`Topic: ${topicLabel(gen.data.meta, selPage.topic)}`, ...(pathLine ? [pathLine] : [])]}
            openLabel="Open page"
            onOpen={entry.data ? () => void openSelection() : null}
            onClear={() => select(null)}
          />
        )}
        {gen.data && selHit && (
          <SelectionCard
            title={`${selHit.rank}. ${hitName(selHit)}`}
            lines={[
              `page ${selHit.page}${matchLabel(selHit.confidence) ? ` · ${matchLabel(selHit.confidence)}` : ''}`,
              ...(pathLine ? [pathLine] : []),
            ]}
            openLabel="Open"
            onOpen={() => void openSelection()}
            onClear={() => select(null)}
          />
        )}
      </div>
    </div>
  )
}
