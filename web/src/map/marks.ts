import type { SearchResponse } from '../api/types'
import type { Mark } from './view'

/** The marks of a response, only when its map generation is the one drawn (L3: marks and tiles agree). */
export function marksOf(response: SearchResponse | undefined, drawn: string | null): Mark[] {
  if (!response || response.map_generation == null || response.map_generation !== drawn) return []
  return response.hits.flatMap((h) =>
    h.map ? [{ rank: h.rank, x: h.map.x, y: h.map.y, topic: h.map.topic }] : [],
  )
}
