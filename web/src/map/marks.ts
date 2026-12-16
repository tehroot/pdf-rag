import type { SearchResponse } from '../api/types'
import type { Mark } from './view'

/** The marks of a response, only when its map generation is the one drawn (L3: marks and tiles agree). */
export function marksOf(response: SearchResponse | undefined, drawn: string | null): Mark[] {
  if (!response || response.map_generation == null || response.map_generation !== drawn) return []
  return response.hits.flatMap((h) =>
    h.map ? [{ rank: h.rank, x: h.map.x, y: h.map.y, topic: h.map.topic }] : [],
  )
}

/** Ranks 1 to NUMBERED_MARKS get a numbered mark; deeper hits (depth 25–100) get a small plain mark. */
export const NUMBERED_MARKS = 10

/** A mark that shows its rank: rank 1 to NUMBERED_MARKS, or the active hit. */
const numbered = (m: Mark, activeRank: number | null) => m.rank <= NUMBERED_MARKS || m.rank === activeRank

/** The marks that show their rank: the first NUMBERED_MARKS and the active one. */
export const numberedMarks = (marks: Mark[], activeRank: number | null): Mark[] =>
  marks.filter((m) => numbered(m, activeRank))

/**
 * The draw order of the marks (deck.gl draws in data order, the last on top): the plain marks
 * first, then the numbered marks from the highest rank down, so rank 1 is on top; the active
 * hit last. Without it, the plain marks of a depth-100 search cover the numbered ones in dense
 * areas of the map.
 */
export function drawOrder(marks: Mark[], activeRank: number | null): Mark[] {
  const key = (m: Mark) => (m.rank === activeRank ? 2 : numbered(m, activeRank) ? 1 : 0)
  return [...marks].sort((a, b) => key(a) - key(b) || b.rank - a.rank)
}
