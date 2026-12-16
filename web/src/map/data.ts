import { useQuery } from '@tanstack/react-query'
import {
  PageShard,
  parseTile,
  parseTileIndex,
  shardOf,
  type PageEntry,
  type Tile,
  type TileIndex,
} from './formats'

/**
 * The public map files (plan §4.1, M6). Same origin in production and dev:
 * /map/current.json = {"generation": "g1"} (no-cache), and /map/<generation>/… for meta.json,
 * tiles/, pages/ and docs.bin.
 */
const MAP = '/map'

export interface TopicInfo {
  id: number
  region: number
  size: number
  terms: string[]
  center: [number, number] | null
}

export interface MapMeta {
  generation: string
  tiles: { zmax: number; cap: number }
  pages: { per_shard: number; shards: number }
  topics: TopicInfo[]
}

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`)
  return (await res.json()) as T
}

/**
 * Which generation to draw (L3). Before a search: the live one (/map/current.json). After a
 * search: the response's map_generation, so the marks and the tiles always come from the same
 * generation. A response without a map generation keeps the live one (its hits are not on the map).
 */
export function pickGeneration(
  current: string | null,
  responseGeneration: string | null | undefined,
): string | null {
  return responseGeneration ?? current
}

export function useCurrentGeneration() {
  return useQuery({
    queryKey: ['map', 'current'],
    queryFn: async () =>
      (await getJson<{ generation: string }>(`${MAP}/current.json`, { cache: 'no-cache' })).generation,
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
}

/** meta.json and tiles/index.json of one generation (immutable, so cached for good). */
export function useGeneration(generation: string | null) {
  return useQuery({
    queryKey: ['map', 'generation', generation],
    queryFn: async () => {
      const [meta, index] = await Promise.all([
        getJson<MapMeta>(`${MAP}/${generation}/meta.json`),
        getJson<unknown>(`${MAP}/${generation}/tiles/index.json`).then(parseTileIndex),
      ])
      if (meta.generation !== generation || index.generation !== generation)
        throw new Error(`map files of generation ${generation} name another generation`)
      return { meta, index, present: presentTiles(index) }
    },
    enabled: generation != null,
    staleTime: Infinity,
    retry: false,
  })
}

/** The set "z/x/y" of non-empty tiles: an absent tile is never requested. */
export function presentTiles(index: TileIndex): Set<string> {
  const s = new Set<string>()
  for (const [z, tiles] of Object.entries(index.levels))
    for (const [tx, ty] of tiles) s.add(`${z}/${tx}/${ty}`)
  return s
}

export async function fetchTile(
  generation: string,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<Tile | null> {
  const res = await fetch(`${MAP}/${generation}/tiles/${z}/${x}/${y}.bin`, { signal })
  if (res.status === 404) return null
  if (!res.ok) throw new Error(`tile ${z}/${x}/${y}: HTTP ${res.status}`)
  return parseTile(await res.arrayBuffer())
}

const shards = new Map<string, Promise<PageShard>>()

/** The page of a dot (M6): page index → shard → doc_id + page number. */
export async function pageOf(
  generation: string,
  pageIndex: number,
  perShard: number,
): Promise<PageEntry | null> {
  const s = shardOf(pageIndex, perShard)
  const key = `${generation}/${s}`
  let p = shards.get(key)
  if (!p) {
    p = fetch(`${MAP}/${generation}/pages/${s}.bin`).then(async (res) => {
      if (!res.ok) throw new Error(`page shard ${s}: HTTP ${res.status}`)
      return PageShard.parse(await res.arrayBuffer())
    })
    p.catch(() => shards.delete(key))
    shards.set(key, p)
  }
  return (await p).get(pageIndex)
}
