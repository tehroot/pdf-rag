import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import {
  DocTable,
  FormatError,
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

export function useCurrentGeneration(enabled = true) {
  return useQuery({
    queryKey: ['map', 'current'],
    queryFn: async () =>
      (await getJson<{ generation: string }>(`${MAP}/current.json`, { cache: 'no-cache' })).generation,
    staleTime: 5 * 60 * 1000,
    retry: false,
    enabled,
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

/** The names.json entry of a topic, or undefined. */
export function namedTopic(names: PageTypeNames | null | undefined, topic: number) {
  return names?.topics[topic]?.id === topic ? names.topics[topic] : names?.topics.find((t) => t.id === topic)
}

/**
 * A topic's label (hover, selection card): its name from names.json (page-type add-on, plan
 * page-type-v1 §6.2) and its page type in words ("frequency, noise · plots") when the
 * generation has one; else its first terms. A topic without terms (pages without a text
 * layer, for example topic 207 of g1) reads "no text", never an empty label.
 */
export function topicLabel(meta: MapMeta | undefined, topic: number, names?: PageTypeNames | null): string {
  const named = namedTopic(names, topic)
  if (named?.name)
    return named.type && named.type !== named.name ? `${named.name} · ${named.type}` : named.name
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
  /** sharded kinds: pages per shard and the shard count, from the manifest */
  pagesPerShard?: number
  shards?: number
  /** page-type kinds: the type-list version (plan page-type-v1 §4) */
  typeVersion?: number
}

export interface Relations {
  files: Partial<Record<RelationKind, RelationFile>>
}

export type RelationKind =
  | 'edges'
  | 'dup_groups'
  | 'topic_graph'
  | 'doc_graph'
  | 'docpaths'
  | 'positions'
  | 'pagetypes'
  | 'pagescores'
  | 'names'

const KNOWN: Record<RelationKind, string> = {
  edges: 'CMEG',
  dup_groups: 'CMDU',
  topic_graph: 'cmtopicgraph',
  doc_graph: 'CMDG',
  docpaths: 'CMDP',
  positions: 'CMPO',
  pagetypes: 'CMPT',
  pagescores: 'CMPS',
  names: 'cmnames',
}

/** Kinds that are read by page index: they need pages_per_shard and shards in the manifest. */
const SHARDED: ReadonlySet<RelationKind> = new Set(['pagetypes', 'pagescores'])

const count = (v: unknown): number | undefined =>
  Number.isInteger(v) && (v as number) > 0 ? (v as number) : undefined

export function parseRelations(json: unknown): Relations | null {
  type Entry = Partial<RelationFile> & { pages_per_shard?: unknown; shards?: unknown; type_version?: unknown }
  const j = json as { format?: string; version?: number; files?: Record<string, Entry> }
  if (j?.format !== 'cmrelations' || j.version !== 1 || !j.files) return null
  const files: Relations['files'] = {}
  for (const [kind, format] of Object.entries(KNOWN) as [RelationKind, string][]) {
    const f = j.files[kind]
    if (f?.format !== format || f.version !== 1 || typeof f.path !== 'string') continue
    const pagesPerShard = count(f.pages_per_shard)
    const shards = count(f.shards)
    if (SHARDED.has(kind) && (pagesPerShard == null || shards == null)) continue
    files[kind] = {
      format: f.format,
      version: f.version,
      path: f.path,
      ...(pagesPerShard != null ? { pagesPerShard } : {}),
      ...(shards != null ? { shards } : {}),
      ...(typeof f.type_version === 'number' ? { typeVersion: f.type_version } : {}),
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

// ---- page-type add-on (plan page-type-v1 §5.1, §6) ------------------------------------------

/** names.json (cmnames v1): region and topic names, the type list, the order of the scores. */
export interface PageTypeNames {
  generation: string
  page_type_version: number
  types: { code: number; name: string; color: string; pages: number }[]
  field_layout: { flags: { bit: number; name: string }[] }
  score_order: string[]
  /** name: subject terms only; type: the page type of the area ("code / tables", "plots"), or null */
  regions: { id: number; name: string; type: string | null; center: [number, number] | null; pages: number }[]
  topics: { id: number; region: number; name: string; type: string | null }[]
}

/** The type-list version this app reads (plan page-type-v1 §4). */
export const PAGE_TYPE_VERSION = 1

export function parseNames(json: unknown): PageTypeNames {
  const j = json as Partial<PageTypeNames> & { format?: string; version?: number }
  if (j?.format !== 'cmnames' || j.version !== 1) throw new FormatError('names.json: not cmnames v1')
  if (
    typeof j.generation !== 'string' ||
    typeof j.page_type_version !== 'number' ||
    !Array.isArray(j.types) ||
    !Array.isArray(j.score_order) ||
    !Array.isArray(j.regions) ||
    !Array.isArray(j.topics) ||
    !Array.isArray(j.field_layout?.flags)
  )
    throw new FormatError('names.json: missing fields')
  return j as PageTypeNames
}

/** The page-type files of a generation whose type-list version this app reads. */
export interface PageTypeAddon {
  names: PageTypeNames
  /** CMPT (all shards for the filter, one shard for a selection card), or null */
  types: RelationFile | null
  /** CMPS (one shard for a selection card), or null */
  scores: RelationFile | null
}

const versionLogged = new Set<string>()

/**
 * The type-list versions of the manifest entries (and of names.json, when loaded) must all be
 * PAGE_TYPE_VERSION. Else the page-type UI is off: no names, filter or scores (logged once).
 */
export function pageTypeVersionOk(
  generation: string,
  files: Relations['files'],
  names?: PageTypeNames | null,
): boolean {
  const versions = [
    files.names?.typeVersion,
    files.pagetypes?.typeVersion,
    files.pagescores?.typeVersion,
    names?.page_type_version,
  ].filter((v) => v !== undefined)
  const bad = versions.find((v) => v !== PAGE_TYPE_VERSION)
  if (bad === undefined) return true
  if (!versionLogged.has(generation)) {
    versionLogged.add(generation)
    console.warn(
      `map ${generation}: page-type version ${bad}, this app reads ${PAGE_TYPE_VERSION}: page types off`,
    )
  }
  return false
}

/**
 * names.json of a generation, loaded with relations.json (small: about 240 KB for g1). The
 * CMPT and CMPS shards are NOT loaded here: see loadAllPageTypes / loadPageTypeShard /
 * loadPageScoreShard (lazy; plan page-type-v1 §6.3, gate G2). null = the add-on is off.
 */
export function usePageTypeAddon(generation: string | null, relations: Relations | null | undefined) {
  const files = relations?.files ?? {}
  const namesFile = files.names
  const ok = generation != null && namesFile != null && pageTypeVersionOk(generation, files)
  const q = useQuery({
    queryKey: ['map', 'names', generation, namesFile?.path],
    queryFn: async () => {
      const names = parseNames(await getJson<unknown>(`${MAP}/${generation}/${namesFile?.path}`))
      if (names.generation !== generation) throw new Error(`names.json names generation ${names.generation}`)
      return names
    },
    enabled: ok,
    staleTime: Infinity,
    retry: 1,
  })
  const names = q.data
  const { pagetypes, pagescores } = files
  return useMemo((): PageTypeAddon | null => {
    if (!ok || !names || !pageTypeVersionOk(generation, { names: namesFile, pagetypes, pagescores }, names))
      return null
    return { names, types: pagetypes ?? null, scores: pagescores ?? null }
  }, [ok, names, generation, namesFile, pagetypes, pagescores])
}
