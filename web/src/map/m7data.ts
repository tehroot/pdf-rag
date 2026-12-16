/**
 * Loaders of the M7 relation files with promise caches (one GET per file or shard per
 * generation; a failed GET is not cached), and the page-index → position lookup.
 */
import { pageOf } from './data'
import { DocTable, shardOf } from './formats'
import {
  DocGraph,
  DocPathShard,
  DupGroups,
  EdgeShard,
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
