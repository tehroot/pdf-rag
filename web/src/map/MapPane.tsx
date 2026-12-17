import type { OrthographicViewState } from '@deck.gl/core'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useLocation, useNavigate, useSearchParams } from 'react-router'
import type { SearchResponse } from '../api/types'
import {
  namedTopic,
  pageOf,
  pickGeneration,
  topicLabel,
  useCurrentGeneration,
  useDocPath,
  useDocTable,
  useGeneration,
  usePageEntry,
  usePageTypeAddon,
  useRelations,
} from './data'
import { typeSwatch, type MapLabel } from './labels'
import { loadAllPageTypes, loadPageScoreShard, loadPageTypeShard } from './m7data'
import {
  pageTypeMatcher,
  parsePageTypeFilter,
  serializePageTypeFilter,
  withPageTypeFilter,
} from './pageTypeFilter'
import { pageTypeLine, parseSelection, scoreRows, withSelection, type Selection } from './selection'
import { ScoreTable, SelectionCard } from './SelectionCard'
import { parseTopicFilter, withTopicFilter } from './topicFilter'
import { TopicsPanel } from './TopicsPanel'
import { parseRelFilter, withRelFilter, type RelKind } from './relFilter'
import { RelationsPanel } from './RelationsPanel'
import { computeRelations } from './relationsView'
import { hitName, matchLabel } from '../search/labels'
import { hitInfo, hitState } from '../search/links'
import { rememberReturn, searchPath } from '../search/returnTo'
import { findSaved, isFull, removePage, savePage, type PageInfo } from '../saved/store'
import { useSavedState } from '../saved/useSaved'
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
  const here = useLocation().pathname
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
  // the ring of the selection; MapView keys its layers on the numbers, not on this object
  const hitMark = selHit ? marks.find((k) => k.rank === selHit.rank) : undefined
  const ring = selPage ? { x: selPage.x, y: selPage.y } : hitMark ? { x: hitMark.x, y: hitMark.y } : null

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
  const ptFilter = parsePageTypeFilter(params)
  const [panel, setPanel] = useState<'topics' | 'relations' | null>(
    topicFilter.chosen != null || ptFilter != null ? 'topics' : null,
  )

  // ---- page-type add-on (plan page-type-v1 §6): names with relations.json; shards lazily --------
  const addon = usePageTypeAddon(gen.data ? generation : null, relations.data)
  const [ptOpen, setPtOpen] = useState(ptFilter != null)
  const typesFile = addon?.types ?? null
  // all CMPT shards: only when the filter is set or the "Page type" section is open (gate G2)
  const allTypes = useQuery({
    queryKey: ['map', 'pagetypes', generation],
    queryFn: () => loadAllPageTypes(generation as string, typesFile!),
    enabled: typesFile != null && (ptFilter != null || (ptOpen && panel === 'topics')),
    staleTime: Infinity,
    retry: 1,
  })
  const ptKey = ptFilter ? serializePageTypeFilter(ptFilter) : ''
  const ptData = allTypes.data
  const pageFilter = useMemo(() => {
    const f = parsePageTypeFilter(new URLSearchParams({ pt: ptKey }))
    if (!f || !ptData) return null
    const match = pageTypeMatcher(f)
    return {
      key: ptKey,
      pass: (i: number) => {
        const field = ptData.fieldOf(i)
        return field != null && match(field)
      },
      matching: ptData.countWhere(match),
    }
  }, [ptKey, ptData])
  // one CMPT shard and one CMPS shard for the card of a selected page
  const scoresFile = addon?.scores ?? null
  const selIndex = selPage?.pageIndex ?? null
  const selField = useQuery({
    queryKey: ['map', 'pagetype', generation, selIndex],
    queryFn: async () =>
      (await loadPageTypeShard(generation as string, typesFile!, selIndex!))?.fieldOf(selIndex!) ?? null,
    enabled: typesFile != null && selIndex != null,
    staleTime: Infinity,
    retry: 1,
  })
  const selScores = useQuery({
    queryKey: ['map', 'pagescores', generation, selIndex],
    queryFn: async () =>
      (await loadPageScoreShard(generation as string, scoresFile!, selIndex!))?.scoresOf(selIndex!) ?? null,
    enabled: scoresFile != null && selIndex != null,
    staleTime: Infinity,
    retry: 1,
  })
  // the score table is tall: it covers the map center (the selected dot) on a small map, so
  // it shows on request; the choice stays for the next selection
  const [showScores, setShowScores] = useState(false)
  const names = addon?.names ?? null
  const meta = gen.data?.meta
  const regionNames = useMemo(
    (): MapLabel[] =>
      names
        ? names.regions.flatMap((r) =>
            r.center
              ? [
                  {
                    text: r.name,
                    x: r.center[0],
                    y: r.center[1],
                    weight: r.pages,
                    swatch: typeSwatch(r.type, names),
                  },
                ]
              : [],
          )
        : [],
    [names],
  )
  // topic names on the map: subject terms only (the type is the swatch colour)
  const topicNames = useMemo(
    (): MapLabel[] =>
      names && meta
        ? meta.topics.flatMap((t) => {
            const n = namedTopic(names, t.id)
            return t.center
              ? [
                  {
                    text: n?.name ?? topicLabel(meta, t.id),
                    x: t.center[0],
                    y: t.center[1],
                    weight: t.size,
                    swatch: typeSwatch(n?.type, names),
                  },
                ]
              : []
          })
        : [],
    [names, meta],
  )

  // ---- Relations (M7 step 3) ------------------------------------------------------------------
  const relFilter = parseRelFilter(params)
  const files = relations.data?.files ?? {}
  const availableKinds: RelKind[] = [
    ...(files.edges ? (['sim'] as const) : []),
    ...(files.docpaths ? (['doc'] as const) : []),
    ...(files.doc_graph && files.docpaths ? (['reldoc'] as const) : []),
    ...(files.topic_graph ? (['topic'] as const) : []),
  ]
  const relHits = useMemo(
    () =>
      (props.response?.map_generation === generation ? (props.response?.hits ?? []) : []).flatMap((h) =>
        h.map ? [{ docId: h.doc_id, page: h.page, x: h.map.x, y: h.map.y }] : [],
      ),
    [props.response, generation],
  )
  const relSel = selPage
    ? {
        pageIndex: selPage.pageIndex,
        docId: entry.data?.docId ?? null,
        page: entry.data?.page ?? null,
        topic: selPage.topic,
        x: selPage.x,
        y: selPage.y,
      }
    : selHit && ring
      ? {
          pageIndex: null,
          docId: selHit.doc_id,
          page: selHit.page,
          topic: selHit.map?.topic ?? -1,
          x: ring.x,
          y: ring.y,
        }
      : null
  const relKey = JSON.stringify([relSel, relHits.map((h) => `${h.docId}:${h.page}`), relFilter, files])
  const relView = useQuery({
    queryKey: ['map', 'relview', generation, relKey],
    queryFn: () =>
      computeRelations({
        gen: generation as string,
        perShard,
        meta: gen.data!.meta,
        available: {
          edges: !!files.edges,
          dups: !!files.dup_groups,
          docGraph: !!files.doc_graph,
          topicGraph: !!files.topic_graph,
          docpaths: !!files.docpaths,
          positions: !!files.positions,
        },
        sel: relSel,
        hits: relHits,
        filter: relFilter,
      }),
    enabled: gen.data != null && relations.data != null && generation != null,
    staleTime: Infinity,
    placeholderData: (prev) => prev,
  })
  const setRel = (patch: Partial<typeof relFilter>) =>
    setParams(withRelFilter(params, { ...relFilter, ...patch }), { replace: true })
  const focusName = relFilter.focusDoc ? (docs.data?.accession(relFilter.focusDoc) ?? null) : null
  const docActions = (docId: string | null) => {
    const actions: { label: string; onClick: () => void; pressed?: boolean }[] = []
    const dupCount = relView.data?.dupCount ?? 0
    if (selPage && dupCount > 0)
      actions.push({
        label: relFilter.dups ? 'Hide identical pages' : 'Show identical pages',
        pressed: relFilter.dups,
        onClick: () => setRel({ dups: !relFilter.dups }),
      })
    if (docId && availableKinds.includes('doc'))
      actions.push(
        relFilter.focusDoc === docId
          ? { label: 'Clear focus', pressed: true, onClick: () => setRel({ focusDoc: null }) }
          : { label: 'Focus this document', onClick: () => setRel({ focusDoc: docId }) },
      )
    return actions
  }
  const relLines = (): string[] => {
    const v = relView.data
    if (!v) return []
    const out: string[] = []
    if (selPage && v.dupCount != null && v.dupCount > 0)
      out.push(`${v.dupCount} identical ${v.dupCount === 1 ? 'page' : 'pages'} elsewhere`)
    for (const r of v.related.slice(0, 3))
      out.push(
        `Related: ${r.accession ?? 'untitled'} · ${Math.round(r.strength * 100)} %${r.dup > 0 ? ' · duplicate' : ''}`,
      )
    return out
  }

  const select = (s: Selection | null) => setParams(withSelection(params, s), { replace: true })

  // Save page / Saved (saved-list-v1 §2.4), as SaveToggle; left out when the list is full
  const savedState = useSavedState()
  const saveAction = (info: PageInfo | null) => {
    if (!info) return []
    const saved = findSaved(info.doc_id, info.page, savedState) != null
    if (!saved && isFull(savedState)) return []
    return [
      {
        label: saved ? 'Saved' : 'Save page',
        pressed: saved,
        onClick: () => (saved ? removePage(info.doc_id, info.page) : savePage(info)),
      },
    ]
  }
  const query = params.get('q')

  async function openSelection(s: Selection | null = selection) {
    if (s?.kind === 'hit') {
      const to = props.hitLink(s.rank)
      const hit = props.response?.hits.find((h) => h.rank === s.rank)
      if (to) {
        rememberReturn()
        navigate(to, { state: hit ? hitState(hit, searchPath(window.location.search)) : undefined })
      }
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
      // Start from the URL as it is now, not from `params`: BrowserRouter changes the history at
      // once but renders the new location in a transition. Until that render, `params` can be
      // older than the URL, and a write from it puts back a value that was just removed (view=).
      // After a navigation to another page (a result link), this pane can still be mounted for
      // that render: then it writes nothing, or it would navigate back to the search page.
      if (window.location.pathname !== here) return
      const now = new URLSearchParams(window.location.search)
      const next = new URLSearchParams(now)
      next.set('mx', (x / WORLD).toFixed(5))
      next.set('my', (y / WORLD).toFixed(5))
      next.set('mz', (viewState.zoom as number).toFixed(2))
      if (next.toString() !== now.toString()) setParams(next, { replace: true })
    }, 400)
    return () => clearTimeout(t)
  }, [viewState, params, setParams, here])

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
          aria-expanded={panel === 'relations'}
          onClick={() => setPanel(panel === 'relations' ? null : 'relations')}
        >
          Relations
        </button>
        <button
          type="button"
          className={styles.expand}
          aria-expanded={panel === 'topics'}
          onClick={() => setPanel(panel === 'topics' ? null : 'topics')}
        >
          {topicFilter.chosen != null ? `Topics (${topicFilter.chosen.length})` : 'Topics'}
          {ptFilter != null && names ? ' · page type' : ''}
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
            path={hasPaths && relFilter.kinds.includes('doc') ? docPath.path : null}
            relations={relView.data ?? null}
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
            labelOf={(t) => topicLabel(gen.data?.meta, t, names)}
            regionNames={regionNames}
            topicNames={topicNames}
            pageFilter={pageFilter}
            viewState={viewState}
            onViewState={setViewState}
          />
        )}
        {gen.data && panel === 'relations' && (
          <RelationsPanel
            available={availableKinds}
            filter={relFilter}
            focusName={focusName}
            capped={relView.data?.capped ?? false}
            onChange={(f) => setParams(withRelFilter(params, f), { replace: true })}
            onClose={() => setPanel(null)}
          />
        )}
        {gen.data && panel === 'topics' && (
          <TopicsPanel
            meta={gen.data.meta}
            filter={topicFilter}
            pageTypes={
              names && typesFile
                ? {
                    names,
                    filter: ptFilter,
                    open: ptOpen,
                    matching: allTypes.isPending ? null : (pageFilter?.matching ?? null),
                    loading: allTypes.isFetching,
                    onOpen: setPtOpen,
                    onChange: (f) => setParams(withPageTypeFilter(params, f), { replace: true }),
                  }
                : null
            }
            onChange={(f) => setParams(withTopicFilter(params, f), { replace: true })}
            onClose={() => setPanel(null)}
          />
        )}
        {gen.data && selPage && (
          <SelectionCard
            title={
              entry.data
                ? `${docs.data?.accession(entry.data.docId) ?? 'Untitled document'}, page ${entry.data.page}`
                : 'Selected page'
            }
            lines={[
              `Topic: ${topicLabel(gen.data.meta, selPage.topic, names)}`,
              ...(names && typesFile
                ? selField.data != null
                  ? [pageTypeLine(names, selField.data)]
                  : [selField.isPending ? 'Page type: loading…' : 'Page type: not known']
                : []),
              ...(pathLine ? [pathLine] : []),
              ...relLines(),
            ]}
            extra={
              showScores && names && selField.data != null && selScores.data ? (
                <ScoreTable rows={scoreRows(names, selField.data, selScores.data)} />
              ) : null
            }
            actions={[
              ...saveAction(
                entry.data
                  ? {
                      doc_id: entry.data.docId,
                      page: entry.data.page,
                      accession: docs.data?.accession(entry.data.docId) ?? null,
                    }
                  : null,
              ),
              ...docActions(entry.data?.docId ?? null),
              ...(names && selField.data != null && selScores.data
                ? [
                    {
                      label: showScores ? 'Hide scores' : 'Show scores',
                      pressed: showScores,
                      onClick: () => setShowScores(!showScores),
                    },
                  ]
                : []),
            ]}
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
              ...relLines(),
            ]}
            openLabel="Open"
            onOpen={() => void openSelection()}
            actions={[...saveAction(hitInfo(selHit, query ?? '')), ...docActions(selHit.doc_id)]}
            onClear={() => select(null)}
          />
        )}
      </div>
    </div>
  )
}
