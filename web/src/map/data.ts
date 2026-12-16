import { useQuery } from '@tanstack/react-query'
import {
  DocTable,
  PageShard,
  parseTile,
  parseTileIndex,
  shardOf,
  type PageEntry,
  type Tile,
  type TileIndex,
} from './formats'
import { loadDocPathShard } from './m7data'
import { docPathShard, type PathPage } from './m7formats'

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
  regions?: { id: number; size: number; terms: string[]; topics: number[] }[]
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

/** docs.bin of a generation: doc_id → accession (about 390 KB; once per generation). */
export function useDocTable(generation: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ['map', 'docs', generation],
    queryFn: async () => {
      const res = await fetch(`${MAP}/${generation}/docs.bin`)
      if (!res.ok) throw new Error(`docs.bin: HTTP ${res.status}`)
      return DocTable.parse(await res.arrayBuffer())
    },
    enabled: enabled && generation != null,
    staleTime: Infinity,
    retry: 1,
  })
}

/** The page of a page index (M6), as a query. */
export function usePageEntry(generation: string | null, pageIndex: number | null, perShard: number) {
  return useQuery({
    queryKey: ['map', 'page', generation, pageIndex],
    queryFn: () => pageOf(generation as string, pageIndex as number, perShard),
    enabled: generation != null && pageIndex != null,
    staleTime: Infinity,
    retry: 1,
  })
}

/**
 * A topic's label: its first terms. A topic without terms (pages without a text layer, for
 * example topic 207 of g1) reads "no text", never an empty label.
 */
export function topicLabel(meta: MapMeta | undefined, topic: number): string {
  const terms =
    meta?.topics[topic]?.id === topic
      ? meta.topics[topic]?.terms
      : meta?.topics.find((t) => t.id === topic)?.terms
  const words = (terms ?? []).filter((w) => w.trim() !== '').slice(0, 4)
  return words.length ? words.join(', ') : 'no text'
}

/**
 * relations.json of a generation (M7, cmrelations v1): which relation files exist. meta.json is
 * immutable and cached for a year, so it cannot announce files that are added later; relations.json
 * is a MUTABLE manifest (no-cache, revalidated: the default fetch). 404 = no relations. A kind
 * counts only when its format and version are ones this app reads; new kinds may appear later.
 */
export interface RelationFile {
  format: string
  version: number
  path: string
}

export interface Relations {
  files: Partial<Record<RelationKind, RelationFile>>
}

export type RelationKind = 'edges' | 'dup_groups' | 'topic_graph' | 'doc_graph' | 'docpaths' | 'positions'

const KNOWN: Record<RelationKind, string> = {
  edges: 'CMEG',
  dup_groups: 'CMDU',
  topic_graph: 'cmtopicgraph',
  doc_graph: 'CMDG',
  docpaths: 'CMDP',
  positions: 'CMPO',
}

export function parseRelations(json: unknown): Relations | null {
  const j = json as { format?: string; version?: number; files?: Record<string, Partial<RelationFile>> }
  if (j?.format !== 'cmrelations' || j.version !== 1 || !j.files) return null
  const files: Relations['files'] = {}
  for (const [kind, format] of Object.entries(KNOWN) as [RelationKind, string][]) {
    const f = j.files[kind]
    if (f?.format === format && f.version === 1 && typeof f.path === 'string') {
      files[kind] = { format: f.format, version: f.version, path: f.path }
    }
  }
  return { files }
}

export function useRelations(generation: string | null) {
  return useQuery({
    queryKey: ['map', 'relations', generation],
    queryFn: async (): Promise<Relations | null> => {
      const res = await fetch(`${MAP}/${generation}/relations.json`)
      if (res.status === 404) return null
      if (!res.ok) throw new Error(`relations.json: HTTP ${res.status}`)
      return parseRelations(await res.json())
    },
    enabled: generation != null,
    staleTime: 10 * 60 * 1000,
    retry: false,
  })
}

/**
 * The page path of a document (kind 2). The shard comes from the shared loader cache
 * (m7data), so the relations layers never fetch the same shard a second time.
 */
export function useDocPath(generation: string | null, docId: string | null, enabled: boolean) {
  const shard = docId ? docPathShard(docId) : null
  const q = useQuery({
    queryKey: ['map', 'docpaths', generation, shard],
    queryFn: () => loadDocPathShard(generation as string, shard as string),
    enabled: enabled && generation != null && shard != null,
    staleTime: Infinity,
    retry: 1,
  })
  const path: PathPage[] | null = q.data && docId ? q.data.pathOf(docId) : null
  return { path, isPending: q.isPending && q.fetchStatus !== 'idle' }
}
