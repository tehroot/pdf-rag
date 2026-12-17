/**
 * Region and topic names on the map (plan page-type-v1 §6.1, §6.2; user review 2026-12-16).
 *
 * - A name is subject terms only. A colour swatch before the name gives the page type of the
 *   region or topic (names.json `type`); a subject area (type null) has no swatch.
 * - The names grow with the zoom, between a minimum and a maximum pixel size.
 * - Only the names in the view are placed. An identical name shows once, on the largest
 *   region or topic. A name that overlaps a larger one is left out. The overlap test uses the
 *   pixel size and the text width at the current zoom.
 */
import type { PageTypeNames } from './data'
import { WORLD } from './view'

export type Rgb = [number, number, number]

export interface MapLabel {
  text: string
  /** map space [0, 1], y down */
  x: number
  y: number
  /** larger first when names overlap or repeat (pages of the region or topic) */
  weight: number
  /** the swatch colour of the page type, or null (a subject area) */
  swatch: Rgb | null
}

export interface PlacedLabel extends MapLabel {
  /** text width in pixels at the placement size */
  width: number
}

export type NameKind = 'regions' | 'topics'

/**
 * The pixel size of the names at a zoom: it doubles with each zoom step (the names grow with
 * the map), between the minimum and the maximum.
 */
export const NAME_SIZE: Record<NameKind, { atZoom: number; size: number; min: number; max: number }> = {
  regions: { atZoom: 0, size: 12, min: 10, max: 20 },
  topics: { atZoom: 2, size: 12, min: 12, max: 18 },
}

export function nameSize(kind: NameKind, zoom: number): number {
  const s = NAME_SIZE[kind]
  return Math.min(s.max, Math.max(s.min, s.size * 2 ** (zoom - s.atZoom)))
}

/**
 * The swatch: a dot of SWATCH_DOT px with a 2 px halo ring before the text (twice the size of
 * a map dot, so it does not read as one); SWATCH_PX = the dot and the gap after it.
 */
export const SWATCH_DOT = 10
export const SWATCH_PX = 14

/** Fallback text width: about 0.6 em per character (tests; the browser measures). */
export const estimateWidth = (text: string, size: number): number => text.length * size * 0.6

/** The view in map space [0, 1]: the visible rectangle. */
export interface MapRect {
  x0: number
  y0: number
  x1: number
  y1: number
}

/**
 * The names to draw: in the view, each text once (the largest weight), without overlap,
 * larger weight first. Each box has a gap around it (0.75 em at the sides, 0.5 em above and
 * below), so the text breathes and the dense parts of the map thin out.
 */
export function placeLabels(
  labels: MapLabel[],
  zoom: number,
  size: number,
  view: MapRect | null = null,
  measure: (text: string, size: number) => number = estimateWidth,
): PlacedLabel[] {
  const k = WORLD * 2 ** zoom
  const placed: { l: PlacedLabel; x0: number; y0: number; x1: number; y1: number }[] = []
  const seen = new Set<string>()
  const order = [...labels].sort((a, b) => b.weight - a.weight || a.text.localeCompare(b.text))
  for (const l of order) {
    if (!l.text || seen.has(l.text)) continue
    if (view && (l.x < view.x0 || l.x > view.x1 || l.y < view.y0 || l.y > view.y1)) continue
    const width = measure(l.text, size)
    const w = width + (l.swatch ? SWATCH_PX : 0) + 1.5 * size
    const h = 2 * size
    const cx = l.x * k
    const cy = l.y * k
    const r = { l: { ...l, width }, x0: cx - w / 2, y0: cy - h / 2, x1: cx + w / 2, y1: cy + h / 2 }
    if (placed.some((p) => r.x0 < p.x1 && p.x0 < r.x1 && r.y0 < p.y1 && p.y0 < r.y1)) continue
    placed.push(r)
    seen.add(l.text)
  }
  return placed.map((p) => p.l)
}

const FIGURE_KINDS = ['plots', 'circuits / diagrams', 'photos / figures']

/**
 * The swatch colour of a names.json `type`: its first type ("code / tables" → code). A fine
 * figure kind (plots, circuits / diagrams, photos / figures) takes the colour of "figure".
 * null for a subject area or an unknown type.
 */
export function typeSwatch(type: string | null | undefined, names: PageTypeNames): Rgb | null {
  if (!type) return null
  const known = [...names.types.map((t) => t.name), ...FIGURE_KINDS].sort((a, b) => b.length - a.length)
  const first = known.find((k) => type === k || type.startsWith(`${k} / `))
  if (!first) return null
  const name = FIGURE_KINDS.includes(first) ? 'figure' : first
  const hex = names.types.find((t) => t.name === name)?.color
  return hex ? hexRgb(hex) : null
}

export function hexRgb(hex: string): Rgb | null {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex.trim())
  return m ? [parseInt(m[1] ?? '', 16), parseInt(m[2] ?? '', 16), parseInt(m[3] ?? '', 16)] : null
}

/**
 * Text and halo colours of the names per colour scheme: the --text and --bg-sunk tokens of
 * src/app/tokens.css (--bg-sunk is the map background), so the names follow the app theme
 * (prefers-color-scheme). A unit test checks them against tokens.css and their contrast.
 */
export const NAME_COLORS: Record<'light' | 'dark', { text: Rgb; halo: Rgb }> = {
  light: { text: [0x16, 0x18, 0x1d], halo: [0xf3, 0xf4, 0xf6] },
  dark: { text: [0xe6, 0xe8, 0xeb], halo: [0x1b, 0x1e, 0x24] },
}

/** WCAG 2 contrast ratio of two colours. */
export function contrast(a: Rgb, b: Rgb): number {
  const lum = (c: Rgb) =>
    c
      .map((v) => v / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
      .reduce((s, v, i) => s + v * ([0.2126, 0.7152, 0.0722][i] ?? 0), 0)
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p) as [number, number]
  return (x + 0.05) / (y + 0.05)
}
