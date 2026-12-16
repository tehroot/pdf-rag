/**
 * Readers of the public map files of one generation (corpus map plan §4.1, worker A's
 * formats): CMTL tiles (M4), CMPG page shards (M6) and CMDC docs.bin. All numbers are
 * little-endian. A reader refuses a file that does not match its table: a bad file must not
 * draw wrong dots.
 */

export class FormatError extends Error {}

const ascii = (v: DataView, off: number, n: number) =>
  String.fromCharCode(...Array.from({ length: n }, (_, i) => v.getUint8(off + i)))

function header(v: DataView, magic: string, size: number, sizeOffset: number, name: string) {
  if (v.byteLength < 16 || ascii(v, 0, 4) !== magic) throw new FormatError(`${name}: not a ${magic} file`)
  const version = v.getUint16(4, true)
  if (version !== 1) throw new FormatError(`${name}: format version ${version}, reader knows 1`)
  const got = v.getUint16(sizeOffset, true)
  if (got !== size) throw new FormatError(`${name}: record size ${got}, expected ${size}`)
}

// ---- UUID helpers (16 bytes in the order of the canonical hex string) ------------------------

export function uuidToBytes(id: string): Uint8Array {
  const hex = id.replace(/-/g, '')
  if (!/^[0-9a-f]{32}$/.test(hex)) throw new FormatError(`not a UUID: ${id}`)
  const out = new Uint8Array(16)
  for (let i = 0; i < 16; i++) out[i] = Number.parseInt(hex.slice(i * 2, i * 2 + 2), 16)
  return out
}

export function bytesToUuid(b: Uint8Array, off = 0): string {
  let h = ''
  for (let i = 0; i < 16; i++) h += (b[off + i] ?? 0).toString(16).padStart(2, '0')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

function compareBytes(a: Uint8Array, aOff: number, b: Uint8Array): number {
  for (let i = 0; i < 16; i++) {
    const d = (a[aOff + i] ?? 0) - (b[i] ?? 0)
    if (d !== 0) return d
  }
  return 0
}

// ---- CMTL tiles (M4) ---------------------------------------------------------------------------

export const TILE_HEADER_BYTES = 24
export const TILE_RECORD_BYTES = 12

/** One tile, decoded to map space. Records are in draw order (highest priority first). */
export interface Tile {
  z: number
  tx: number
  ty: number
  /** records in this file */
  count: number
  /** pages in the area of the tile; count < total means the tile is a sample */
  total: number
  x: Float64Array
  y: Float64Array
  topic: Uint16Array
  pageIndex: Uint32Array
}

/** Tile-local u16 → map space: x = (t + (u + 0.5) / 65536) / 2^z (the center of the cell). */
export function tileToMap(t: number, u: number, z: number): number {
  return (t + (u + 0.5) / 65536) / 2 ** z
}

export function parseTile(buf: ArrayBuffer): Tile {
  const v = new DataView(buf)
  if (v.byteLength < TILE_HEADER_BYTES) throw new FormatError('tile: shorter than its header')
  header(v, 'CMTL', TILE_RECORD_BYTES, 6, 'tile')
  const z = v.getUint16(8, true)
  const tx = v.getUint16(10, true)
  const ty = v.getUint16(12, true)
  const count = v.getUint32(16, true)
  const total = v.getUint32(20, true)
  if (v.byteLength !== TILE_HEADER_BYTES + count * TILE_RECORD_BYTES)
    throw new FormatError(`tile: ${v.byteLength} bytes, header says ${count} records`)
  if (count > total) throw new FormatError(`tile: count ${count} > total ${total}`)
  const x = new Float64Array(count)
  const y = new Float64Array(count)
  const topic = new Uint16Array(count)
  const pageIndex = new Uint32Array(count)
  for (let i = 0; i < count; i++) {
    const o = TILE_HEADER_BYTES + i * TILE_RECORD_BYTES
    x[i] = tileToMap(tx, v.getUint16(o, true), z)
    y[i] = tileToMap(ty, v.getUint16(o + 2, true), z)
    topic[i] = v.getUint16(o + 4, true)
    pageIndex[i] = v.getUint32(o + 8, true)
  }
  return { z, tx, ty, count, total, x, y, topic, pageIndex }
}

/** tiles/index.json: the non-empty tiles per z as [tx, ty, count, total]. */
export interface TileIndex {
  generation: string
  zmax: number
  cap: number
  levels: Record<string, [number, number, number, number][]>
}

export function parseTileIndex(json: unknown): TileIndex {
  const j = json as Partial<TileIndex> & { format?: string; version?: number }
  if (j?.format !== 'cmtile-index' || j.version !== 1)
    throw new FormatError('tiles/index.json: not cmtile-index v1')
  if (
    typeof j.zmax !== 'number' ||
    typeof j.cap !== 'number' ||
    !j.levels ||
    typeof j.generation !== 'string'
  )
    throw new FormatError('tiles/index.json: missing fields')
  return { generation: j.generation, zmax: j.zmax, cap: j.cap, levels: j.levels }
}

// ---- CMPG page shards (M6) ---------------------------------------------------------------------

export const PAGE_ENTRY_BYTES = 36
export const PAGES_PER_SHARD = 4096

export interface PageEntry {
  pointId: string
  docId: string
  page: number
}

export function shardOf(pageIndex: number, perShard = PAGES_PER_SHARD): number {
  return Math.floor(pageIndex / perShard)
}

export class PageShard {
  readonly first: number
  readonly count: number
  private readonly bytes: Uint8Array
  private readonly view: DataView

  private constructor(first: number, count: number, bytes: Uint8Array, view: DataView) {
    this.first = first
    this.count = count
    this.bytes = bytes
    this.view = view
  }

  static parse(buf: ArrayBuffer): PageShard {
    const v = new DataView(buf)
    header(v, 'CMPG', PAGE_ENTRY_BYTES, 6, 'page shard')
    const first = v.getUint32(8, true)
    const count = v.getUint32(12, true)
    if (v.byteLength !== 16 + count * PAGE_ENTRY_BYTES)
      throw new FormatError(`page shard: ${v.byteLength} bytes, header says ${count} entries`)
    return new PageShard(first, count, new Uint8Array(buf), v)
  }

  /** The page of a page index, or null when the index is not in this shard. */
  get(pageIndex: number): PageEntry | null {
    const i = pageIndex - this.first
    if (!Number.isInteger(i) || i < 0 || i >= this.count) return null
    const o = 16 + i * PAGE_ENTRY_BYTES
    return {
      pointId: bytesToUuid(this.bytes, o),
      docId: bytesToUuid(this.bytes, o + 16),
      page: this.view.getUint32(o + 32, true),
    }
  }
}

// ---- CMDC docs.bin -------------------------------------------------------------------------------

export const DOC_ENTRY_BYTES = 32

export class DocTable {
  readonly count: number
  private readonly bytes: Uint8Array

  private constructor(count: number, bytes: Uint8Array) {
    this.count = count
    this.bytes = bytes
  }

  static parse(buf: ArrayBuffer): DocTable {
    const v = new DataView(buf)
    header(v, 'CMDC', DOC_ENTRY_BYTES, 6, 'docs.bin')
    const count = v.getUint32(8, true)
    if (v.byteLength !== 16 + count * DOC_ENTRY_BYTES)
      throw new FormatError(`docs.bin: ${v.byteLength} bytes, header says ${count} entries`)
    const bytes = new Uint8Array(buf)
    for (let i = 1; i < count; i++) {
      const prev = new Uint8Array(buf, 16 + (i - 1) * DOC_ENTRY_BYTES, 16)
      if (compareBytes(bytes, 16 + i * DOC_ENTRY_BYTES, prev) <= 0)
        throw new FormatError(`docs.bin: doc ids not strictly sorted at entry ${i}`)
    }
    return new DocTable(count, bytes)
  }

  /** The doc index (position in docs.bin) of a document, or -1. */
  indexOf(docId: string): number {
    const key = uuidToBytes(docId)
    let lo = 0
    let hi = this.count - 1
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1
      const c = compareBytes(this.bytes, 16 + mid * DOC_ENTRY_BYTES, key)
      if (c < 0) lo = mid + 1
      else if (c > 0) hi = mid - 1
      else return mid
    }
    return -1
  }

  /** The doc_id at a doc index (the order of CMDG), or null. */
  docIdAt(index: number): string | null {
    return Number.isInteger(index) && index >= 0 && index < this.count
      ? bytesToUuid(this.bytes, 16 + index * DOC_ENTRY_BYTES)
      : null
  }

  /** The accession at a doc index, or null. */
  accessionAt(index: number): string | null {
    const id = this.docIdAt(index)
    return id ? this.accession(id) : null
  }

  /** The accession of a document, or null (no entry, or no accession: 16 zero bytes). */
  accession(docId: string): string | null {
    const key = uuidToBytes(docId)
    let lo = 0
    let hi = this.count - 1
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1
      const c = compareBytes(this.bytes, 16 + mid * DOC_ENTRY_BYTES, key)
      if (c < 0) lo = mid + 1
      else if (c > 0) hi = mid - 1
      else {
        const o = 16 + mid * DOC_ENTRY_BYTES + 16
        let s = ''
        for (let i = 0; i < 16; i++) {
          const ch = this.bytes[o + i] ?? 0
          if (ch === 0) break
          s += String.fromCharCode(ch)
        }
        return s || null
      }
    }
    return null
  }
}
