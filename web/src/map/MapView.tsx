import { OrthographicView, type OrthographicViewState, type PickingInfo } from '@deck.gl/core'
import { TileLayer } from '@deck.gl/geo-layers'
import { LineLayer, PathLayer, ScatterplotLayer, TextLayer } from '@deck.gl/layers'
import DeckGL from '@deck.gl/react'
import { useMemo, useState, useSyncExternalStore } from 'react'
import { applyFocus, dotColors, dotRadii, type PageFilter } from './colors'
import { fetchTile } from './data'
import type { Tile } from './formats'
import type { PathPage } from './m7formats'
import type { Line, RelationView } from './relationsView'
import styles from './MapView.module.css'
import {
  NAME_COLORS,
  nameSize,
  placeLabels,
  SWATCH_DOT,
  SWATCH_PX,
  type MapLabel,
  type MapRect,
  type NameKind,
  type PlacedLabel,
} from './labels'
import { drawOrder, NUMBERED_MARKS, numberedMarks } from './marks'
import { WORLD, type Mark } from './view'

export interface MapViewProps {
  generation: string
  zmax: number
  present: ReadonlySet<string>
  marks: Mark[]
  activeRank: number | null
  onActiveRank: (rank: number | null) => void
  /** the selection ring (map space), or null */
  ring: { x: number; y: number } | null
  /** the selected document's pages in page order (kind 2), or null */
  path: PathPage[] | null
  /** a click on a dot selects its page; a double click selects and opens */
  onSelectPage: (s: { pageIndex: number; x: number; y: number; topic: number }, open: boolean) => void
  /** a click on a search mark selects its hit; a double click selects and opens */
  onSelectMark: (rank: number, open: boolean) => void
  /** a click on the empty map clears the selection */
  onClear: () => void
  /** Enter on the focused map opens the selection */
  onOpen: () => void
  /** the Relations layers (M7 step 3), or null */
  relations: RelationView | null
  /** topics chosen in the topic filter (step 1b): they keep their color with the hit topics; null = no filter */
  chosenTopics: number[] | null
  /** hover label of a topic ("no text" when it has no terms) */
  labelOf: (topic: number) => string
  /** region names (zoom < TOPIC_ZOOM) and topic names (zoom ≥ TOPIC_ZOOM) from names.json; [] = none */
  regionNames: MapLabel[]
  topicNames: MapLabel[]
  /** the page-type filter (page-type v1 §6.3) once its shards are loaded, else null; key = the URL value */
  pageFilter: { key: string; pass: PageFilter } | null
  viewState: OrthographicViewState
  onViewState: (v: OrthographicViewState) => void
}

const view = new OrthographicView({ id: 'map', flipY: true })

const NAME_FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
const NAME_WEIGHT: Record<NameKind, number> = { regions: 700, topics: 600 }

/** Text width of a name in pixels: the canvas metrics of the name font, measured once at 100 px. */
const widths = new Map<string, number>()
let measureCtx: CanvasRenderingContext2D | null | undefined
function measureName(text: string, px: number, kind: NameKind): number {
  const key = `${kind}|${text}`
  let w = widths.get(key)
  if (w == null) {
    if (measureCtx === undefined) measureCtx = document.createElement('canvas').getContext('2d')
    if (!measureCtx) return text.length * px * 0.6
    measureCtx.font = `${NAME_WEIGHT[kind]} 100px ${NAME_FONT}`
    w = measureCtx.measureText(text).width
    widths.set(key, w)
  }
  return (w * px) / 100
}

/** The colour scheme of the system, as the app tokens use it (prefers-color-scheme). */
const DARK = '(prefers-color-scheme: dark)'
function usePrefersDark(): boolean {
  return useSyncExternalStore(
    (on) => {
      const m = window.matchMedia?.(DARK)
      m?.addEventListener('change', on)
      return () => m?.removeEventListener('change', on)
    },
    () => window.matchMedia?.(DARK).matches ?? false,
  )
}

/** Topic links (kind 3) show only below this zoom: at the scale of the whole map. */
export const TOPIC_ZOOM = 2

const line = (
  id: string,
  data: Line[],
  color: [number, number, number, number],
  width: (w: number) => number,
) =>
  new LineLayer<Line>({
    id,
    data,
    getSourcePosition: (l) => [l.from[0] * WORLD, l.from[1] * WORLD],
    getTargetPosition: (l) => [l.to[0] * WORLD, l.to[1] * WORLD],
    getColor: color,
    widthUnits: 'pixels',
    getWidth: (l) => width(l.w),
  })

export function MapView(p: MapViewProps) {
  const [hover, setHover] = useState<{ x: number; y: number; text: string } | null>(null)
  // Gate G2: the names layer is added only after the first view's tiles have loaded. Its first
  // draw builds the font atlas and the text shaders on the main thread (about 0.5 s in a
  // software WebGL); before the tiles, that work delays them.
  const [tilesLoaded, setTilesLoaded] = useState(false)
  // the map size in pixels (deck.gl onResize): the names are placed for the visible part only
  const [viewSize, setViewSize] = useState<[number, number] | null>(null)
  // the topics that keep their color: the hit topics of a search and the chosen topics (step 1b)
  const chosenKey = p.chosenTopics?.join(',') ?? ''
  const hitTopics = useMemo(
    () => new Set([...p.marks.map((m) => m.topic), ...(chosenKey ? chosenKey.split(',').map(Number) : [])]),
    [p.marks, chosenKey],
  )
  const hitKey = [...hitTopics].sort((a, b) => a - b).join(',')
  const { generation, zmax, present, marks, activeRank, path, relations } = p
  // the ring as a stable object: the parent builds a new one on every render
  const ringX = p.ring?.x ?? null
  const ringY = p.ring?.y ?? null
  const ring = useMemo(() => (ringX != null && ringY != null ? { x: ringX, y: ringY } : null), [ringX, ringY])
  const lowZoom = (p.viewState.zoom as number) < TOPIC_ZOOM
  // the focus set and its trigger key, once per result array (the query keeps it stable)
  const focusPages = relations?.focusPages ?? null
  const focus = useMemo(() => (focusPages ? new Set(focusPages) : null), [focusPages])
  const focusKey = useMemo(() => (focusPages ? focusPages.join(',') : ''), [focusPages])
  const pageFilter = p.pageFilter
  const colorKey = `${hitKey}|${focusKey}|${pageFilter?.key ?? ''}`

  // Names (labels.ts): region names when zoomed out, topic names when zoomed in. They grow with
  // the zoom; the placement runs again per 0.05 zoom step and per 1/8 view of panning.
  const nameKind: NameKind = lowZoom ? 'regions' : 'topics'
  const nameSource = lowZoom ? p.regionNames : p.topicNames
  const zoom = p.viewState.zoom as number
  const zq = Math.round(zoom * 20) / 20
  const size = nameSize(nameKind, zq)
  const [tx = WORLD / 2, ty = WORLD / 2] = (p.viewState.target as number[] | undefined) ?? []
  const stepPx = viewSize ? Math.max(viewSize[0], viewSize[1]) / 8 : 0
  const qx = stepPx ? Math.round((tx * 2 ** zq) / stepPx) : 0
  const qy = stepPx ? Math.round((ty * 2 ** zq) / stepPx) : 0
  const names = useMemo(() => {
    let view: MapRect | null = null
    if (viewSize && stepPx) {
      const k = WORLD * 2 ** zq
      // the view around the quantized center, one step wider on each side
      const hw = viewSize[0] / 2 + stepPx
      const hh = viewSize[1] / 2 + stepPx
      view = {
        x0: (qx * stepPx - hw) / k,
        x1: (qx * stepPx + hw) / k,
        y0: (qy * stepPx - hh) / k,
        y1: (qy * stepPx + hh) / k,
      }
    }
    return placeLabels(nameSource, zq, size, view, (text, px) => measureName(text, px, nameKind))
  }, [nameSource, zq, size, viewSize, stepPx, qx, qy, nameKind])
  const dark = usePrefersDark()
  const theme = NAME_COLORS[dark ? 'dark' : 'light']
  const namesLayers = useMemo(() => {
    const swatchPx = (l: PlacedLabel) => (l.swatch ? SWATCH_PX : 0)
    const left = (l: PlacedLabel) => -(l.width + swatchPx(l)) / 2
    const k = 2 ** zq
    return [
      new TextLayer<PlacedLabel>({
        id: `names-${nameKind}`,
        data: names,
        getPosition: (l) => [l.x * WORLD, l.y * WORLD],
        getText: (l) => l.text,
        getSize: size,
        sizeUnits: 'pixels',
        getTextAnchor: 'start',
        getAlignmentBaseline: 'center',
        getPixelOffset: (l) => [left(l) + swatchPx(l), 0],
        getColor: [...theme.text, 255],
        fontFamily: NAME_FONT,
        fontWeight: NAME_WEIGHT[nameKind],
        characterSet: 'auto',
        fontSettings: { sdf: true },
        outlineWidth: 0.8,
        outlineColor: [...theme.halo, 255],
        updateTriggers: { getPixelOffset: size },
      }),
      // the type swatch: a dot (the dots' shader, no second font atlas) left of the text; its
      // pixel offset is turned into map units at the placement zoom (< 2 px off between steps)
      new ScatterplotLayer<PlacedLabel>({
        id: `names-${nameKind}-swatch`,
        data: names.filter((l) => l.swatch),
        getPosition: (l) => [l.x * WORLD + (left(l) + SWATCH_DOT / 2) / k, l.y * WORLD],
        radiusUnits: 'pixels',
        getRadius: SWATCH_DOT / 2,
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: 2,
        getFillColor: (l) => [...(l.swatch ?? theme.text), 255],
        getLineColor: [...theme.halo, 255],
        updateTriggers: { getPosition: [size, zq] },
      }),
    ]
  }, [names, nameKind, size, theme, zq])

  // Memoized: the hover label changes on every mouse move and must not rebuild the layers.
  const layers = useMemo(
    () => [
      new TileLayer<Tile | null>({
        id: `tiles-${generation}`,
        tileSize: WORLD,
        minZoom: 0,
        maxZoom: zmax,
        extent: [0, 0, WORLD, WORLD],
        getTileData: ({ index, signal }) =>
          present.has(`${index.z}/${index.x}/${index.y}`)
            ? fetchTile(generation, index.z, index.x, index.y, signal)
            : null,
        pickable: true,
        onViewportLoad: () => setTilesLoaded(true),
        updateTriggers: { renderSubLayers: colorKey },
        renderSubLayers: (props) => {
          const t = props.data as Tile | null
          if (!t) return null
          const positions = new Float32Array(t.count * 2)
          for (let i = 0; i < t.count; i++) {
            positions[i * 2] = (t.x[i] ?? 0) * WORLD
            positions[i * 2 + 1] = (t.y[i] ?? 0) * WORLD
          }
          return new ScatterplotLayer({
            id: `${props.id}-dots`,
            data: {
              length: t.count,
              attributes: {
                getPosition: { value: positions, size: 2 },
                getFillColor: {
                  value: focus
                    ? applyFocus(
                        dotColors(t.topic, hitTopics, t.pageIndex, pageFilter?.pass),
                        t.pageIndex,
                        focus,
                      )
                    : dotColors(t.topic, hitTopics, t.pageIndex, pageFilter?.pass),
                  size: 4,
                  normalized: true,
                },
                getRadius: { value: dotRadii(t.topic, hitTopics, t.pageIndex, pageFilter?.pass), size: 1 },
              },
            },
            radiusUnits: 'pixels',
            pickable: true,
            updateTriggers: { getFillColor: colorKey, getRadius: colorKey },
          })
        },
      }),
      // the document path (kind 2): its pages in page order. Under the other relation lines and
      // light: a long document crosses the whole map and must not hide them.
      new PathLayer<{ points: [number, number][] }>({
        id: 'doc-path',
        data: path && path.length > 1 ? [{ points: path.map((q) => [q.x * WORLD, q.y * WORLD]) }] : [],
        getPath: (d) => d.points,
        widthUnits: 'pixels',
        getWidth: 1.5,
        getColor: [230, 85, 13, 120],
        jointRounded: true,
        capRounded: true,
      }),
      new ScatterplotLayer<PathPage>({
        id: 'doc-path-ends',
        data: path && path.length > 0 ? [path[0] as PathPage, path[path.length - 1] as PathPage] : [],
        getPosition: (q) => [q.x * WORLD, q.y * WORLD],
        radiusUnits: 'pixels',
        getRadius: 5,
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: 1.5,
        getFillColor: [230, 85, 13, 255],
        getLineColor: [255, 255, 255, 255],
      }),
      // M7 relation layers, over the path, under the marks and the ring
      line(
        'topic-links',
        lowZoom ? (relations?.topicLinks ?? []) : [],
        [110, 110, 120, 150],
        (w) => 0.5 + w * 8,
      ),
      new ScatterplotLayer<[number, number]>({
        id: 'related-pages',
        data: relations?.related.flatMap((r) => r.pages) ?? [],
        getPosition: (q) => [q[0] * WORLD, q[1] * WORLD],
        radiusUnits: 'pixels',
        getRadius: 3.5,
        getFillColor: [123, 63, 196, 220],
      }),
      line('related-links', relations?.relatedLinks ?? [], [123, 63, 196, 200], (w) => 1 + w * 5),
      new ScatterplotLayer<{ center: [number, number]; dup: number }>({
        id: 'related-centers',
        data: relations?.related ?? [],
        getPosition: (r) => [r.center[0] * WORLD, r.center[1] * WORLD],
        radiusUnits: 'pixels',
        getRadius: 6,
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: 1.5,
        // a related document that shares exact-duplicate pages is marked crimson
        getFillColor: (r) => (r.dup > 0 ? [200, 30, 60, 255] : [123, 63, 196, 255]),
        getLineColor: [255, 255, 255, 255],
      }),
      line(
        'page-edges',
        relations?.pageEdges ?? [],
        [0, 140, 130, 220],
        (w) => 0.5 + Math.max(0, (w - 0.5) / 0.5) * 3.5,
      ),
      line('dup-links', relations?.dupLinks ?? [], [200, 30, 60, 220], () => 1.5),
      new ScatterplotLayer<Mark>({
        id: 'marks',
        data: drawOrder(marks, activeRank),
        getPosition: (m) => [m.x * WORLD, m.y * WORLD],
        radiusUnits: 'pixels',
        // solid marks with a white rim, so they stand out on any dot color; the active one is larger and darker
        getRadius: (m) => (m.rank === activeRank ? 15 : m.rank <= NUMBERED_MARKS ? 12 : 6),
        stroked: true,
        lineWidthUnits: 'pixels',
        // plain marks (rank > 10) get a thin rim, so a dense group does not turn white
        getLineWidth: (m) => (m.rank <= NUMBERED_MARKS || m.rank === activeRank ? 2 : 1),
        getFillColor: (m) => (m.rank === activeRank ? [12, 52, 110, 255] : [29, 95, 184, 255]),
        getLineColor: [255, 255, 255, 255],
        pickable: true,
        updateTriggers: { getRadius: activeRank, getFillColor: activeRank, getLineWidth: activeRank },
      }),
      new TextLayer<Mark>({
        id: 'mark-numbers',
        data: numberedMarks(drawOrder(marks, activeRank), activeRank),
        getPosition: (m) => [m.x * WORLD, m.y * WORLD],
        getText: (m) => String(m.rank),
        getSize: (m) => (m.rank === activeRank ? 14 : 12),
        getColor: [255, 255, 255, 255],
        fontWeight: 700,
        updateTriggers: { getSize: activeRank },
      }),
      // the selection: an orange ring with a white rim, distinct from the blue search marks
      new ScatterplotLayer<{ x: number; y: number }>({
        id: 'selection',
        data: ring ? [ring] : [],
        getPosition: (r) => [r.x * WORLD, r.y * WORLD],
        radiusUnits: 'pixels',
        getRadius: 17,
        filled: false,
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: 4,
        getLineColor: [230, 85, 13, 255],
      }),
      new ScatterplotLayer<{ x: number; y: number }>({
        id: 'selection-rim',
        data: ring ? [ring] : [],
        getPosition: (r) => [r.x * WORLD, r.y * WORLD],
        radiusUnits: 'pixels',
        getRadius: 20,
        filled: false,
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: 2,
        getLineColor: [255, 255, 255, 230],
      }),
    ],
    [
      generation,
      zmax,
      present,
      marks,
      activeRank,
      ring,
      path,
      relations,
      lowZoom,
      focus,
      hitTopics,
      colorKey,
      pageFilter,
    ],
  )
  // the names over the relation lines, under the search marks and the selection
  const allLayers = useMemo(() => {
    const at = layers.findIndex((l) => l.id === 'marks')
    return tilesLoaded && names.length > 0
      ? [...layers.slice(0, at), ...namesLayers, ...layers.slice(at)]
      : layers
  }, [layers, namesLayers, tilesLoaded, names.length])

  function onClick(info: PickingInfo, tapCount: number) {
    const open = tapCount >= 2
    if (info.layer?.id === 'marks' && info.object) {
      p.onSelectMark((info.object as Mark).rank, open)
      return
    }
    const tile = (info as PickingInfo & { tile?: { content?: Tile | null } }).tile?.content
    const idx = info.index
    if (!info.picked || !tile || idx < 0) {
      p.onClear()
      return
    }
    const pageIndex = tile.pageIndex[idx]
    if (pageIndex == null) return
    p.onSelectPage({ pageIndex, x: tile.x[idx] ?? 0, y: tile.y[idx] ?? 0, topic: tile.topic[idx] ?? 0 }, open)
  }

  function onHover(info: PickingInfo) {
    p.onActiveRank(info.layer?.id === 'marks' && info.object ? (info.object as Mark).rank : null)
    const tile = (info as PickingInfo & { tile?: { content?: Tile | null } }).tile?.content
    if (info.picked && tile && info.index >= 0 && info.layer?.id !== 'marks') {
      const topic = tile.topic[info.index] ?? 0
      setHover({ x: info.x, y: info.y, text: p.labelOf(topic) })
    } else if (hover) {
      setHover(null)
    }
  }

  return (
    <div
      className={styles.map}
      data-testid="map"
      data-generation={p.generation}
      data-marks={p.marks.length}
      data-active-rank={p.activeRank ?? ''}
      data-path-pages={p.path?.length ?? 0}
      data-emphasis={hitKey}
      data-edges={relations?.pageEdges.length ?? 0}
      data-related={relations?.related.length ?? 0}
      data-topic-links={lowZoom ? (relations?.topicLinks.length ?? 0) : 0}
      data-dup-links={relations?.dupLinks.length ?? 0}
      data-focus={relations?.focusPages?.length ?? 0}
      data-names={tilesLoaded && names.length > 0 ? nameKind : ''}
      data-name-count={tilesLoaded ? names.length : 0}
      data-name-size={tilesLoaded && names.length > 0 ? size.toFixed(1) : ''}
      data-page-filter={pageFilter?.key ?? ''}
      data-view={JSON.stringify({ target: p.viewState.target, zoom: p.viewState.zoom })}
      tabIndex={0}
      aria-label="Map of the archive. Click a dot to select it; Enter opens the selection."
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          e.preventDefault()
          p.onOpen()
        }
      }}
    >
      <DeckGL
        views={view}
        viewState={p.viewState}
        controller={{ dragRotate: false, doubleClickZoom: false }}
        layers={allLayers}
        onViewStateChange={({ viewState }) => p.onViewState(viewState as OrthographicViewState)}
        onResize={({ width, height }) => setViewSize([width, height])}
        onHover={onHover}
        onClick={(info, event) => onClick(info, (event as { tapCount?: number }).tapCount ?? 1)}
        getCursor={({ isHovering, isDragging }) =>
          isDragging ? 'grabbing' : isHovering ? 'pointer' : 'grab'
        }
      />
      {hover && (
        <div
          className={styles.hover}
          style={{ left: hover.x + 12, top: hover.y + 12 }}
          data-testid="hover-label"
        >
          {hover.text}
        </div>
      )}
    </div>
  )
}
