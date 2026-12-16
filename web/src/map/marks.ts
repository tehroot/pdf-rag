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

/** The marks that show their rank: the first NUMBERED_MARKS and the active one. */
export const numberedMarks = (marks: Mark[], activeRank: number | null): Mark[] =>
  marks.filter((m) => m.rank <= NUMBERED_MARKS || m.rank === activeRank)
