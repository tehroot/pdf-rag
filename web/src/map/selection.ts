/**
 * The map selection (M7 step 1), in the URL (U1):
 * - a dot: sel=<page index>_<x>_<y>_<topic> (map space; enough for the ring and the topic
 *   label right after a reload, before any page shard loads),
 * - a search mark: hit=<rank>.
 * A click selects; Enter, a double click or the card's button opens (M6, changed by M7).
 */
import type { PageTypeNames } from './data'
import { flagsOf, primaryOf } from './pageTypeFilter'

export type Selection =
  { kind: 'page'; pageIndex: number; x: number; y: number; topic: number } | { kind: 'hit'; rank: number }

export function parseSelection(params: URLSearchParams): Selection | null {
  const sel = params.get('sel')
  if (sel) {
    const [i, x, y, t] = sel.split('_').map(Number)
    if (
      Number.isInteger(i) &&
      (i as number) >= 0 &&
      [x, y].every((v) => Number.isFinite(v) && (v as number) >= 0 && (v as number) <= 1) &&
      Number.isInteger(t) &&
      (t as number) >= 0
    ) {
      return { kind: 'page', pageIndex: i as number, x: x as number, y: y as number, topic: t as number }
    }
  }
  const hit = Number(params.get('hit'))
  if (Number.isInteger(hit) && hit >= 1) return { kind: 'hit', rank: hit }
  return null
}

/** The params with this selection (or none); other params stay. */
export function withSelection(params: URLSearchParams, s: Selection | null): URLSearchParams {
  const next = new URLSearchParams(params)
  next.delete('sel')
  next.delete('hit')
  if (s?.kind === 'page') next.set('sel', `${s.pageIndex}_${s.x.toFixed(5)}_${s.y.toFixed(5)}_${s.topic}`)
  if (s?.kind === 'hit') next.set('hit', String(s.rank))
  return next
}

export function hasSelection(params: URLSearchParams): boolean {
  return params.has('sel') || params.has('hit')
}

// ---- page type on the card of a selected page (plan page-type-v1 §6.3a) ----------------------

/** Field v1: the primary type and the flag bit of each score byte, in names.json score_order. */
const SCORE_PRIMARY_V1 = [2, 2, 3, 4, 1, 5, 6, 6, 6, 7, null, 1]
const SCORE_FLAG_V1 = [5, 5, 6, 7, 11, 8, 9, 9, 9, 10, 15, null]

/** One card line: "Page type: code", and its flags: "Page type: code · flags: tables, bad text layer". */
export function pageTypeLine(names: PageTypeNames, field: number): string {
  const type = names.types.find((t) => t.code === primaryOf(field))?.name ?? 'unknown'
  const flagName = new Map(names.field_layout.flags.map((f) => [f.bit, f.name]))
  const flags = flagsOf(field).map((b) => flagName.get(b) ?? `flag ${b}`)
  return `Page type: ${type}${flags.length ? ` · flags: ${flags.join(', ')}` : ''}`
}

export interface ScoreRow {
  name: string
  /** [0, 1] */
  value: number
  /** the row is a fine class of the page's primary type, or of one of its flags */
  mark: 'primary type' | 'flag' | null
  /** the color of the row's primary type (names.json), or null */
  color: string | null
}

/** One row per score byte, in names.json score_order (12 rows; [] for another layout). */
export function scoreRows(names: PageTypeNames, field: number, scores: number[]): ScoreRow[] {
  if (names.score_order.length !== SCORE_PRIMARY_V1.length || scores.length !== SCORE_PRIMARY_V1.length)
    return []
  const primary = primaryOf(field)
  const flags = new Set(flagsOf(field))
  return names.score_order.map((name, i) => {
    const p = SCORE_PRIMARY_V1[i] ?? null
    const bit = SCORE_FLAG_V1[i] ?? null
    return {
      name,
      value: scores[i] ?? 0,
      mark: p === primary ? 'primary type' : bit != null && flags.has(bit) ? 'flag' : null,
      color: names.types.find((t) => t.code === p)?.color ?? null,
    }
  })
}
