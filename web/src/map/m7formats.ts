/**
 * Readers of the M7 relation files of one generation (plan §4.5.1, worker A): CMEG page
 * edges (kind 1), CMDU duplicate groups, the topic graph JSON (kind 3), CMDG document
 * relations (kind D) and CMDP document paths (kind 2). All numbers are little-endian; the
 * bodies are structs of arrays with 4-byte aligned u32 blocks, so they are read as typed
 * array views without a copy (every browser runs little-endian). A reader refuses a file
 * that does not match its table.
 */
import { FormatError, bytesToUuid, uuidToBytes } from './formats'

export const NO_EDGE = 0xffffffff

function magic(buf: ArrayBuffer, want: string, name: string): DataView {
  const v = new DataView(buf)
  const got = v.byteLength >= 4 ? String.fromCharCode(...new Uint8Array(buf, 0, 4)) : ''
  if (got !== want) throw new FormatError(`${name}: not a ${want} file`)
  const version = v.getUint16(4, true)
  if (version !== 1) throw new FormatError(`${name}: format version ${version}, reader knows 1`)
  return v
}

function length(buf: ArrayBuffer, want: number, name: string) {
  if (buf.byteLength !== want) throw new FormatError(`${name}: ${buf.byteLength} bytes, header says ${want}`)
}

// ---- CMEG page edges (kind 1) ---------------------------------------------------------------

export interface Edge {
  page: number
  similarity: number
}

export class EdgeShard {
  readonly k: number
  readonly first: number
  readonly count: number
  readonly lo: number
  readonly hi: number
  private readonly nbr: Uint32Array
  private readonly dup: Uint32Array
  private readonly q: Uint8Array

  private constructor(k: number, first: number, count: number, lo: number, hi: number, buf: ArrayBuffer) {
    this.k = k
    this.first = first
    this.count = count
    this.lo = lo
    this.hi = hi
    this.nbr = new Uint32Array(buf, 24, count * k)
    this.dup = new Uint32Array(buf, 24 + 4 * count * k, count)
    this.q = new Uint8Array(buf, 24 + 4 * count * k + 4 * count, count * k)
  }

  static parse(buf: ArrayBuffer): EdgeShard {
    const v = magic(buf, 'CMEG', 'edges')
    const k = v.getUint16(6, true)
    const first = v.getUint32(8, true)
    const n = v.getUint32(12, true)
    length(buf, 24 + 5 * n * k + 4 * n, 'edges')
    return new EdgeShard(k, first, n, v.getFloat32(16, true), v.getFloat32(20, true), buf)
  }

  private row(pageIndex: number): number | null {
    const i = pageIndex - this.first
    return Number.isInteger(i) && i >= 0 && i < this.count ? i : null
  }

  /** The page's neighbors, high similarity first; empty slots are left out. */
  edgesOf(pageIndex: number): Edge[] {
    const i = this.row(pageIndex)
    if (i == null) return []
    const out: Edge[] = []
    for (let j = i * this.k; j < (i + 1) * this.k; j++) {
      const page = this.nbr[j] ?? NO_EDGE
      if (page === NO_EDGE) continue
      out.push({ page, similarity: this.lo + ((this.q[j] ?? 0) * (this.hi - this.lo)) / 255 })
    }
    return out
  }

  /** The exact-duplicate group id of a page, or null for a unique page (or a page not in this shard). */
  dupGroupOf(pageIndex: number): number | null {
    const i = this.row(pageIndex)
    if (i == null) return null
    const g = this.dup[i] ?? NO_EDGE
    return g === NO_EDGE ? null : g
  }
}

// ---- CMDU duplicate groups ------------------------------------------------------------------

export class DupGroups {
  readonly count: number
  private readonly ids: Uint32Array
  private readonly offsets: Uint32Array
  private readonly members: Uint32Array

  private constructor(ids: Uint32Array, offsets: Uint32Array, members: Uint32Array) {
    this.count = ids.length
    this.ids = ids
    this.offsets = offsets
    this.members = members
  }

  static parse(buf: ArrayBuffer): DupGroups {
    const v = magic(buf, 'CMDU', 'dup_groups.bin')
    const g = v.getUint32(8, true)
    const m = v.getUint32(12, true)
    length(buf, 16 + 4 * (2 * g + 1 + m), 'dup_groups.bin')
    const ids = new Uint32Array(buf, 16, g)
    const offsets = new Uint32Array(buf, 16 + 4 * g, g + 1)
    const members = new Uint32Array(buf, 20 + 8 * g, m)
    if (offsets[0] !== 0 || offsets[g] !== m) throw new FormatError('dup_groups.bin: bad offsets')
    return new DupGroups(ids, offsets, members)
  }

  /** The member page indices of a group (ascending), or [] for an unknown group id. */
  membersOf(groupId: number): number[] {
    let lo = 0
    let hi = this.count - 1
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1
      const id = this.ids[mid] ?? 0
      if (id < groupId) lo = mid + 1
      else if (id > groupId) hi = mid - 1
      else return Array.from(this.members.subarray(this.offsets[mid], this.offsets[mid + 1]))
    }
    return []
  }
}

// ---- topic graph (kind 3) -------------------------------------------------------------------

export interface TopicGraph {
  generation: string
  k: number
  nodes: { id: number; region: number; size: number; center: [number, number] | null; self: number }[]
  links: { a: number; b: number; w: number; n: number }[]
}

export function parseTopicGraph(json: unknown): TopicGraph {
  const j = json as Partial<TopicGraph> & { format?: string; version?: number }
  if (j?.format !== 'cmtopicgraph' || j.version !== 1)
    throw new FormatError('topic_graph.json: not cmtopicgraph v1')
  if (!Array.isArray(j.nodes) || !Array.isArray(j.links) || typeof j.generation !== 'string')
    throw new FormatError('topic_graph.json: missing fields')
  return { generation: j.generation, k: j.k ?? 0, nodes: j.nodes, links: j.links }
}

// ---- CMDG document relations (kind D) -------------------------------------------------------

export interface Relation {
  /** doc index (position in docs.bin) */
  doc: number
  strength: number
  /** exact-duplicate groups the two documents share; > 0 = "duplicate" */
  dup: number
}

export class DocGraph {
  readonly m: number
  readonly count: number
  private readonly rel: Uint32Array
  private readonly q: Uint16Array
  private readonly dup: Uint16Array

  private constructor(m: number, count: number, buf: ArrayBuffer) {
    this.m = m
    this.count = count
    this.rel = new Uint32Array(buf, 16, count * m)
    this.q = new Uint16Array(buf, 16 + 4 * count * m, count * m)
    this.dup = new Uint16Array(buf, 16 + 6 * count * m, count * m)
  }

  static parse(buf: ArrayBuffer): DocGraph {
    const v = magic(buf, 'CMDG', 'doc_graph.bin')
    const m = v.getUint16(6, true)
    const c = v.getUint32(8, true)
    length(buf, 16 + 8 * c * m, 'doc_graph.bin')
    return new DocGraph(m, c, buf)
  }

  /** The related documents of a doc index, strongest first; empty slots are left out. */
  relatedOf(docIndex: number): Relation[] {
    if (!Number.isInteger(docIndex) || docIndex < 0 || docIndex >= this.count) return []
    const out: Relation[] = []
    for (let j = docIndex * this.m; j < (docIndex + 1) * this.m; j++) {
      const doc = this.rel[j] ?? NO_EDGE
      if (doc === NO_EDGE) continue
      out.push({ doc, strength: (this.q[j] ?? 0) / 65535, dup: this.dup[j] ?? 0 })
    }
    return out
  }
}

// ---- CMDP document paths (kind 2) -----------------------------------------------------------

export interface PathPage {
  page: number
  pageIndex: number
  /** map space [0, 1], y down */
  x: number
  y: number
  topic: number
}

/** The shard of a document: the first byte of its doc_id, two lower-case hex digits. */
export function docPathShard(docId: string): string {
  return docId.slice(0, 2).toLowerCase()
}

export class DocPathShard {
  readonly docs: number
  readonly records: number
  private readonly bytes: Uint8Array
  private readonly view: DataView

  private constructor(docs: number, records: number, buf: ArrayBuffer) {
    this.docs = docs
    this.records = records
    this.bytes = new Uint8Array(buf)
    this.view = new DataView(buf)
  }

  static parse(buf: ArrayBuffer): DocPathShard {
    const v = magic(buf, 'CMDP', 'docpaths')
    const size = v.getUint16(6, true)
    if (size !== 16) throw new FormatError(`docpaths: record size ${size}, expected 16`)
    const d = v.getUint32(8, true)
    const p = v.getUint32(12, true)
    length(buf, 16 + 24 * d + 16 * p, 'docpaths')
    const s = new DocPathShard(d, p, buf)
    for (let i = 1; i < d; i++) {
      if (s.compareKey(16 + 24 * i, s.bytes.subarray(16 + 24 * (i - 1), 16 + 24 * (i - 1) + 16)) <= 0)
        throw new FormatError(`docpaths: doc ids not strictly sorted at entry ${i}`)
    }
    return s
  }

  private compareKey(off: number, key: Uint8Array): number {
    for (let i = 0; i < 16; i++) {
      const diff = (this.bytes[off + i] ?? 0) - (key[i] ?? 0)
      if (diff !== 0) return diff
    }
    return 0
  }

  /** The pages of a document in page-number order, or null when the document is not in this shard. */
  pathOf(docId: string): PathPage[] | null {
    const key = uuidToBytes(docId)
    let lo = 0
    let hi = this.docs - 1
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1
      const off = 16 + 24 * mid
      const c = this.compareKey(off, key)
      if (c < 0) lo = mid + 1
      else if (c > 0) hi = mid - 1
      else {
        const first = this.view.getUint32(off + 16, true)
        const count = this.view.getUint32(off + 20, true)
        if (first + count > this.records) throw new FormatError('docpaths: a document runs past the records')
        const base = 16 + 24 * this.docs
        const out: PathPage[] = []
        for (let r = first; r < first + count; r++) {
          const o = base + 16 * r
          out.push({
            page: this.view.getUint32(o, true),
            pageIndex: this.view.getUint32(o + 4, true),
            x: this.view.getUint16(o + 8, true) / 65535,
            y: this.view.getUint16(o + 10, true) / 65535,
            topic: this.view.getUint16(o + 12, true),
          })
        }
        return out
      }
    }
    return null
  }

  /** The doc_ids in this shard (tests, debugging). */
  docIds(): string[] {
    return Array.from({ length: this.docs }, (_, i) => bytesToUuid(this.bytes, 16 + 24 * i))
  }
}

// ---- CMPO page positions (by page index; proposal accepted 2026-12-16, worker A writes the final table) --

export class PositionShard {
  readonly first: number
  readonly count: number
  private readonly view: DataView

  private constructor(first: number, count: number, view: DataView) {
    this.first = first
    this.count = count
    this.view = view
  }

  static parse(buf: ArrayBuffer): PositionShard {
    const v = magic(buf, 'CMPO', 'positions')
    const size = v.getUint16(6, true)
    if (size !== 8) throw new FormatError(`positions: record size ${size}, expected 8`)
    const first = v.getUint32(8, true)
    const n = v.getUint32(12, true)
    length(buf, 16 + 8 * n, 'positions')
    return new PositionShard(first, n, v)
  }

  /** Map position (map space) and topic of a page index, or null when it is not in this shard. */
  positionOf(pageIndex: number): { x: number; y: number; topic: number } | null {
    const i = pageIndex - this.first
    if (!Number.isInteger(i) || i < 0 || i >= this.count) return null
    const o = 16 + 8 * i
    return {
      x: this.view.getUint16(o, true) / 65535,
      y: this.view.getUint16(o + 2, true) / 65535,
      topic: this.view.getUint16(o + 4, true),
    }
  }
}

// ---- CMPT page types and CMPS page scores (page-type add-on, plan page-type-v1 §5.1) --------
// Header (16 bytes): magic, u16 version 1, u16 record size (2 / 12), u32 first, u32 count.

function pageAddon(buf: ArrayBuffer, want: string, name: string, size: number) {
  const v = magic(buf, want, name)
  const got = v.getUint16(6, true)
  if (got !== size) throw new FormatError(`${name}: record size ${got}, expected ${size}`)
  const first = v.getUint32(8, true)
  const count = v.getUint32(12, true)
  length(buf, 16 + size * count, name)
  return { first, count }
}

/** The page-type field (u16) by page index: bits 0-3 the primary type, flags above. */
export class PageTypeShard {
  readonly first: number
  readonly count: number
  readonly field: Uint16Array

  private constructor(first: number, count: number, field: Uint16Array) {
    this.first = first
    this.count = count
    this.field = field
  }

  static parse(buf: ArrayBuffer): PageTypeShard {
    const { first, count } = pageAddon(buf, 'CMPT', 'pagetypes', 2)
    return new PageTypeShard(first, count, new Uint16Array(buf, 16, count))
  }

  /** The field of a page index, or null when the page is not in this shard. */
  fieldOf(pageIndex: number): number | null {
    const i = pageIndex - this.first
    return Number.isInteger(i) && i >= 0 && i < this.count ? (this.field[i] ?? null) : null
  }
}

export const PAGE_SCORES = 12

/** The 12 score bytes by page index (round(255 · s), in the score order of names.json). */
export class PageScoreShard {
  readonly first: number
  readonly count: number
  private readonly bytes: Uint8Array

  private constructor(first: number, count: number, bytes: Uint8Array) {
    this.first = first
    this.count = count
    this.bytes = bytes
  }

  static parse(buf: ArrayBuffer): PageScoreShard {
    const { first, count } = pageAddon(buf, 'CMPS', 'pagescores', PAGE_SCORES)
    return new PageScoreShard(first, count, new Uint8Array(buf, 16, PAGE_SCORES * count))
  }

  /** The 12 scores of a page index in [0, 1], or null when the page is not in this shard. */
  scoresOf(pageIndex: number): number[] | null {
    const i = pageIndex - this.first
    if (!Number.isInteger(i) || i < 0 || i >= this.count) return null
    return Array.from(this.bytes.subarray(i * PAGE_SCORES, (i + 1) * PAGE_SCORES), (b) => b / 255)
  }
}
