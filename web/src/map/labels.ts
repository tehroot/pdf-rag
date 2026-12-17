/**
 * Region and topic names on the map (plan page-type-v1 §6.1, §6.2). A name that would overlap
 * a larger one at the current zoom is left out, so the text stays legible. The overlap test is
 * in screen pixels and depends only on the zoom (a pan moves all names together).
 */
import { WORLD } from './view'

export interface MapLabel {
  text: string
  /** map space [0, 1], y down */
  x: number
  y: number
  /** larger first when names overlap (pages of the region or topic) */
  weight: number
}

/** Approximate box of a one-line name, in pixels: about 0.6 em per character. */
function box(text: string, size: number): [number, number] {
  return [text.length * size * 0.6 + 6, size + 4]
}

/** The names that fit without overlap at this zoom, larger weight first. */
export function placeLabels(labels: MapLabel[], zoom: number, size: number): MapLabel[] {
  const k = WORLD * 2 ** zoom
  const placed: { l: MapLabel; x0: number; y0: number; x1: number; y1: number }[] = []
  const order = [...labels].sort((a, b) => b.weight - a.weight || a.text.localeCompare(b.text))
  for (const l of order) {
    if (!l.text) continue
    const [w, h] = box(l.text, size)
    const cx = l.x * k
    const cy = l.y * k
    const r = { l, x0: cx - w / 2, y0: cy - h / 2, x1: cx + w / 2, y1: cy + h / 2 }
    if (placed.some((p) => r.x0 < p.x1 && p.x0 < r.x1 && r.y0 < p.y1 && p.y0 < r.y1)) continue
    placed.push(r)
  }
  return placed.map((p) => p.l)
}
