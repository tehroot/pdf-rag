/**
 * Loaders of the M7 relation files with promise caches (one GET per file or shard per
 * generation; a failed GET is not cached), and the page-index → position lookup.
 */
import { pageOf, type RelationFile } from './data'
import { DocTable, shardOf } from './formats'
import {
  DocGraph,
  DocPathShard,
  DupGroups,
  EdgeShard,
  PageScoreShard,
  PageTypeShard,
  PositionShard,
  docPathShard,
  parseTopicGraph,
  type PathPage,
  type TopicGraph,
} from './m7formats'

const MAP = '/map'
const cache = new Map<string, Promise<unknown>>()

function once<T>(key: string, load: () => Promise<T>): Promise<T> {
  let p = cache.get(key) as Promise<T> | undefined
  if (!p) {
    p = load()
    p.catch(() => cache.delete(key))
    cache.set(key, p)
  }
  return p
}

async function bin(url: string): Promise<ArrayBuffer | null> {
  const res = await fetch(url)
  if (res.status === 404) return null
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`)
  return res.arrayBuffer()
}

export const loadEdgeShard = (gen: string, shard: number) =>
  once(`${gen}/edges/${shard}`, async () => {
    const b = await bin(`${MAP}/${gen}/edges/${shard}.bin`)
    return b ? EdgeShard.parse(b) : null
  })

export const loadDocPathShard = (gen: string, name: string) =>
  once(`${gen}/docpaths/${name}`, async () => {
    const b = await bin(`${MAP}/${gen}/docpaths/${name}.bin`)
    return b ? DocPathShard.parse(b) : null
  })

export const loadDupGroups = (gen: string) =>
  once(`${gen}/dup_groups`, async () => {
    const b = await bin(`${MAP}/${gen}/dup_groups.bin`)
    return b ? DupGroups.parse(b) : null
  })

export const loadDocGraph = (gen: string) =>
  once(`${gen}/doc_graph`, async () => {
    const b = await bin(`${MAP}/${gen}/doc_graph.bin`)
    return b ? DocGraph.parse(b) : null
  })

export const loadTopicGraph = (gen: string) =>
  once(`${gen}/topic_graph`, async (): Promise<TopicGraph | null> => {
    const res = await fetch(`${MAP}/${gen}/topic_graph.json`)
    if (res.status === 404) return null
    if (!res.ok) throw new Error(`topic_graph.json: HTTP ${res.status}`)
    return parseTopicGraph(await res.json())
  })

export const loadDocTable = (gen: string) =>
  once(`${gen}/docs`, async () => {
    const b = await bin(`${MAP}/${gen}/docs.bin`)
    return b ? DocTable.parse(b) : null
  })

/** The pages of a document in page order (kind 2), or null. */
export async function docPages(gen: string, docId: string): Promise<PathPage[] | null> {
  const s = await loadDocPathShard(gen, docPathShard(docId))
  return s?.pathOf(docId) ?? null
}

export const loadPositionShard = (gen: string, shard: number) =>
  once(`${gen}/positions/${shard}`, async () => {
    const b = await bin(`${MAP}/${gen}/positions/${shard}.bin`)
    return b ? PositionShard.parse(b) : null
  })

/**
 * The map position of a page index: from positions/ (CMPO, one small shard GET) when
 * relations.json lists it; else the chain page shard (M6) → doc_id → docpaths shard. Cached.
 */
export function positionOf(
  gen: string,
  pageIndex: number,
  perShard: number,
  hasPositions: boolean,
): Promise<{ pageIndex: number; x: number; y: number; topic: number } | null> {
  return once(`${gen}/pos/${hasPositions ? 'cmpo' : 'chain'}/${pageIndex}`, async () => {
    if (hasPositions) {
      const s = await loadPositionShard(gen, shardOf(pageIndex, perShard))
      const p = s?.positionOf(pageIndex)
      return p ? { pageIndex, ...p } : null
    }
    const entry = await pageOf(gen, pageIndex, perShard)
    if (!entry) return null
    const pages = await docPages(gen, entry.docId)
    const p = pages?.find((q) => q.pageIndex === pageIndex)
    return p ? { pageIndex, x: p.x, y: p.y, topic: p.topic } : null
  })
}

/** The edges of a page (kind 1), high similarity first. */
export async function edgesOf(gen: string, pageIndex: number, perShard: number) {
  const s = await loadEdgeShard(gen, shardOf(pageIndex, perShard))
  return { edges: s?.edgesOf(pageIndex) ?? [], dupGroup: s?.dupGroupOf(pageIndex) ?? null }
}

// ---- page-type add-on (plan page-type-v1 §6.3, §6.3a): shard paths and sizes from relations.json --

const shardUrl = (gen: string, file: RelationFile, shard: number) =>
  `${MAP}/${gen}/${file.path.replace('{shard}', String(shard))}`

/** The CMPT shard of one page index (a selection card). */
export const loadPageTypeShard = (gen: string, file: RelationFile, pageIndex: number) => {
  const shard = shardOf(pageIndex, file.pagesPerShard as number)
  return once(`${gen}/pagetypes/${shard}`, async () => {
    const b = await bin(shardUrl(gen, file, shard))
    return b ? PageTypeShard.parse(b) : null
  })
}

/** The CMPS shard of one page index (a selection card; never at the first view or for the filter). */
export const loadPageScoreShard = (gen: string, file: RelationFile, pageIndex: number) => {
  const shard = shardOf(pageIndex, file.pagesPerShard as number)
  return once(`${gen}/pagescores/${shard}`, async () => {
    const b = await bin(shardUrl(gen, file, shard))
    return b ? PageScoreShard.parse(b) : null
  })
}

/** The page-type field of every page, by page index (the filter). */
export class PageTypes {
  readonly pagesPerShard: number
  private readonly shards: (PageTypeShard | null)[]

  constructor(pagesPerShard: number, shards: (PageTypeShard | null)[]) {
    this.pagesPerShard = pagesPerShard
    this.shards = shards
  }

  fieldOf(pageIndex: number): number | null {
    return this.shards[Math.floor(pageIndex / this.pagesPerShard)]?.fieldOf(pageIndex) ?? null
  }

  /** The number of pages whose field passes `pass`. */
  countWhere(pass: (field: number) => boolean): number {
    let n = 0
    for (const s of this.shards) if (s) for (const f of s.field) if (pass(f)) n++
    return n
  }
}

/** All CMPT shards (the page-type filter): only when the filter is set or its panel section opens. */
export const loadAllPageTypes = (gen: string, file: RelationFile) =>
  once(`${gen}/pagetypes/all`, async () => {
    const per = file.pagesPerShard as number
    const shards = await Promise.all(
      Array.from({ length: file.shards as number }, (_, s) => loadPageTypeShard(gen, file, s * per)),
    )
    return new PageTypes(per, shards)
  })
