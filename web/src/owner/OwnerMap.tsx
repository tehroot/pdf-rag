import { OrthographicView, type OrthographicViewState, type PickingInfo } from '@deck.gl/core'
import { TileLayer } from '@deck.gl/geo-layers'
import { ScatterplotLayer, TextLayer } from '@deck.gl/layers'
import DeckGL from '@deck.gl/react'
import { useMemo, useState } from 'react'
import { fetchTile } from '../map/data'
import type { Tile } from '../map/formats'
import { drawOrder, numberedMarks, NUMBERED_MARKS } from '../map/marks'
import { fitView, WORLD, type Mark } from '../map/view'
import mapStyles from '../map/MapView.module.css'
import { dotRadius, dotRgba } from './heat'

/** What the view moves to: the marks of a query, or one topic center. A new `key` moves it. */
export type Focus = { key: string; marks: Mark[] } | { key: string; point: [number, number] } | null

const view = new OrthographicView({ id: 'owner-map', flipY: true })

export function OwnerMap(p: {
  generation: string
  zmax: number
  present: ReadonlySet<string>
  /** RGBA per topic id (heat.ts) */
  palette: Uint8Array
  /** a key of the palette's inputs: a change recolors the loaded tiles */
  paletteKey: string
  marks: Mark[]
  focus: Focus
  labelOf: (topic: number) => string
}) {
  const [size, setSize] = useState<[number, number] | null>(null)
  const [viewState, setViewState] = useState<OrthographicViewState | null>(null)
  const [hover, setHover] = useState<{ x: number; y: number; text: string } | null>(null)
  const { generation, zmax, present, palette, paletteKey, marks } = p

  // the first view: the whole map; later, each new focus (state adjusted during render, so
  // no effect and no second render pass)
  const focusKey = p.focus?.key ?? ''
  const [applied, setApplied] = useState<string | null>(null)
  if (size && applied !== focusKey) {
    const [w, h] = size
    const f = p.focus
    setApplied(focusKey)
    if (f && 'marks' in f) setViewState(fitView(f.marks, w, h))
    else if (f && 'point' in f)
      setViewState({
        target: [f.point[0] * WORLD, f.point[1] * WORLD, 0],
        zoom: Math.log2(Math.min(w, h) / WORLD) + 3,
      })
    else setViewState((v) => v ?? fitView([], w, h))
  }

  const layers = useMemo(
    () => [
      new TileLayer<Tile | null>({
        id: `owner-tiles-${generation}`,
        tileSize: WORLD,
        minZoom: 0,
        maxZoom: zmax,
        extent: [0, 0, WORLD, WORLD],
        getTileData: ({ index, signal }) =>
          present.has(`${index.z}/${index.x}/${index.y}`)
            ? fetchTile(generation, index.z, index.x, index.y, signal)
            : null,
        pickable: true,
        updateTriggers: { renderSubLayers: paletteKey },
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
                getFillColor: { value: dotRgba(t.topic, palette), size: 4, normalized: true },
                getRadius: { value: dotRadius(t.topic, palette), size: 1 },
              },
            },
            radiusUnits: 'pixels',
            pickable: true,
            updateTriggers: { getFillColor: paletteKey, getRadius: paletteKey },
          })
        },
      }),
      new ScatterplotLayer<Mark>({
        id: 'owner-marks',
        data: drawOrder(marks, null),
        getPosition: (m) => [m.x * WORLD, m.y * WORLD],
        radiusUnits: 'pixels',
        getRadius: (m) => (m.rank <= NUMBERED_MARKS ? 11 : 5),
        stroked: true,
        lineWidthUnits: 'pixels',
        getLineWidth: (m) => (m.rank <= NUMBERED_MARKS ? 2 : 1),
        getFillColor: [16, 24, 32, 255],
        getLineColor: [255, 255, 255, 255],
      }),
      new TextLayer<Mark>({
        id: 'owner-mark-numbers',
        data: numberedMarks(drawOrder(marks, null), null),
        getPosition: (m) => [m.x * WORLD, m.y * WORLD],
        getText: (m) => String(m.rank),
        getSize: 11,
        getColor: [255, 255, 255, 255],
        fontWeight: 700,
      }),
    ],
    [generation, zmax, present, palette, paletteKey, marks],
  )

  function onHover(info: PickingInfo) {
    const tile = (info as PickingInfo & { tile?: { content?: Tile | null } }).tile?.content
    if (info.picked && tile && info.index >= 0) {
      setHover({ x: info.x, y: info.y, text: p.labelOf(tile.topic[info.index] ?? 0) })
    } else if (hover) {
      setHover(null)
    }
  }

  return (
    <div className={mapStyles.map} data-testid="owner-map" data-marks={marks.length}>
      {viewState && (
        <DeckGL
          views={view}
          viewState={viewState}
          controller={{ dragRotate: false, doubleClickZoom: false }}
          layers={layers}
          onViewStateChange={({ viewState: v }) => setViewState(v as OrthographicViewState)}
          onResize={({ width, height }) => setSize([width, height])}
          onHover={onHover}
          getCursor={({ isDragging }) => (isDragging ? 'grabbing' : 'grab')}
        />
      )}
      {!viewState && (
        // deck.gl reports the size only once it renders; measure the box for the first view
        <div
          style={{ position: 'absolute', inset: 0 }}
          ref={(el) => {
            if (el && !size) setSize([el.clientWidth || 800, el.clientHeight || 600])
          }}
        />
      )}
      {hover && (
        <div className={mapStyles.hover} style={{ left: hover.x + 12, top: hover.y + 12 }}>
          {hover.text}
        </div>
      )}
    </div>
  )
}
