import { OrthographicView, type OrthographicViewState, type PickingInfo } from '@deck.gl/core'
import { TileLayer } from '@deck.gl/geo-layers'
import { ScatterplotLayer, TextLayer } from '@deck.gl/layers'
import DeckGL from '@deck.gl/react'
import { useMemo, useState } from 'react'
import { dotColors, dotRadii } from './colors'
import { fetchTile, pageOf } from './data'
import type { Tile } from './formats'
import styles from './MapView.module.css'
import { WORLD, type Mark } from './view'

export interface MapViewProps {
  generation: string
  zmax: number
  perShard: number
  present: ReadonlySet<string>
  marks: Mark[]
  activeRank: number | null
  onActiveRank: (rank: number | null) => void
  onOpenMark: (rank: number) => void
  onOpenPage: (docId: string, page: number) => void
  viewState: OrthographicViewState
  onViewState: (v: OrthographicViewState) => void
}

const view = new OrthographicView({ id: 'map', flipY: true })

export function MapView(p: MapViewProps) {
  const [busy, setBusy] = useState(false)
  const hitTopics = useMemo(() => new Set(p.marks.map((m) => m.topic)), [p.marks])
  const hitKey = [...hitTopics].sort((a, b) => a - b).join(',')

  const layers = [
    new TileLayer<Tile | null>({
      id: `tiles-${p.generation}`,
      tileSize: WORLD,
      minZoom: 0,
      maxZoom: p.zmax,
      extent: [0, 0, WORLD, WORLD],
      getTileData: ({ index, signal }) =>
        p.present.has(`${index.z}/${index.x}/${index.y}`)
          ? fetchTile(p.generation, index.z, index.x, index.y, signal)
          : null,
      pickable: true,
      updateTriggers: { renderSubLayers: hitKey },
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
              getFillColor: { value: dotColors(t.topic, hitTopics), size: 4, normalized: true },
              getRadius: { value: dotRadii(t.topic, hitTopics), size: 1 },
            },
          },
          radiusUnits: 'pixels',
          pickable: true,
          updateTriggers: { getFillColor: hitKey, getRadius: hitKey },
        })
      },
    }),
    new ScatterplotLayer<Mark>({
      id: 'marks',
      data: p.marks,
      getPosition: (m) => [m.x * WORLD, m.y * WORLD],
      radiusUnits: 'pixels',
      // solid marks with a white rim, so they stand out on any dot color; the active one is larger and darker
      getRadius: (m) => (m.rank === p.activeRank ? 15 : 12),
      stroked: true,
      lineWidthUnits: 'pixels',
      getLineWidth: 2,
      getFillColor: (m) => (m.rank === p.activeRank ? [12, 52, 110, 255] : [29, 95, 184, 255]),
      getLineColor: [255, 255, 255, 255],
      pickable: true,
      updateTriggers: { getRadius: p.activeRank, getFillColor: p.activeRank },
    }),
    new TextLayer<Mark>({
      id: 'mark-numbers',
      data: p.marks,
      getPosition: (m) => [m.x * WORLD, m.y * WORLD],
      getText: (m) => String(m.rank),
      getSize: (m) => (m.rank === p.activeRank ? 14 : 12),
      getColor: [255, 255, 255, 255],
      fontWeight: 700,
      updateTriggers: { getSize: p.activeRank },
    }),
  ]

  async function onClick(info: PickingInfo) {
    if (info.layer?.id === 'marks' && info.object) {
      p.onOpenMark((info.object as Mark).rank)
      return
    }
    const tile = (info as PickingInfo & { tile?: { content?: Tile | null } }).tile?.content
    const idx = info.index
    if (!tile || idx < 0) return
    const pageIndex = tile.pageIndex[idx]
    if (pageIndex == null) return
    setBusy(true)
    try {
      const entry = await pageOf(p.generation, pageIndex, p.perShard)
      if (entry) p.onOpenPage(entry.docId, entry.page)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      className={styles.map}
      data-testid="map"
      data-generation={p.generation}
      data-marks={p.marks.length}
      data-active-rank={p.activeRank ?? ''}
      data-view={JSON.stringify({ target: p.viewState.target, zoom: p.viewState.zoom })}
      aria-busy={busy}
    >
      <DeckGL
        views={view}
        viewState={p.viewState}
        controller={{ dragRotate: false }}
        layers={layers}
        onViewStateChange={({ viewState }) => p.onViewState(viewState as OrthographicViewState)}
        onHover={(info) =>
          p.onActiveRank(info.layer?.id === 'marks' && info.object ? (info.object as Mark).rank : null)
        }
        onClick={(info) => void onClick(info)}
        getCursor={({ isHovering, isDragging }) =>
          isDragging ? 'grabbing' : isHovering ? 'pointer' : 'grab'
        }
      />
    </div>
  )
}
