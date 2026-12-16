import type { OrthographicViewState } from '@deck.gl/core'

/** Map space [0, 1]² is drawn as a 512 × 512 world, so tile z covers 512 / 2^z world units (tileSize 512). */
export const WORLD = 512

/** One numbered mark: a hit with a map position (L4). Positions are map space. */
export interface Mark {
  rank: number
  x: number
  y: number
  topic: number
}

/** The view that shows all marks (L4 "fit to marks"), or the whole map without marks. */
export function fitView(marks: Mark[], width: number, height: number): OrthographicViewState {
  if (marks.length === 0) {
    return { target: [WORLD / 2, WORLD / 2, 0], zoom: Math.log2(Math.min(width, height) / WORLD) }
  }
  const xs = marks.map((m) => m.x * WORLD)
  const ys = marks.map((m) => m.y * WORLD)
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)]
  const span = Math.max(x1 - x0, y1 - y0, WORLD / 16) * 1.4
  return { target: [(x0 + x1) / 2, (y0 + y1) / 2, 0], zoom: Math.log2(Math.min(width, height) / span) }
}
