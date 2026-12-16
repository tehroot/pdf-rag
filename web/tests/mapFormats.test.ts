import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import {
  DocTable,
  FormatError,
  PageShard,
  parseTile,
  parseTileIndex,
  shardOf,
  tileToMap,
  uuidToBytes,
  bytesToUuid,
} from '../src/map/formats'

/**
 * The fixtures in tests/fixtures/map/ were written by WORKER A's encoders
 * (mapbuild/formats.py) from small inputs; expected.json holds those INPUTS. So these tests
 * prove the byte layout on both sides of the P1/P3 interface (plan §4.1).
 */
const dir = new URL('./fixtures/map/', import.meta.url)
const bin = (name: string): ArrayBuffer => {
  const b = readFileSync(new URL(name, dir))
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
}
const expected = JSON.parse(readFileSync(new URL('expected.json', dir), 'utf8')) as {
  tile: {
    z: number
    tx: number
    ty: number
    count: number
    total: number
    points: { x: number; y: number; topic: number; page_index: number }[]
  }
  pages: { page_index: number; point_id: string; doc_id: string; page: number }[]
  docs: { doc_id: string; accession: string | null }[]
}

describe('CMTL tile', () => {
  it('decodes the header, the draw order and map-space positions within one cell', () => {
    const t = parseTile(bin('tile-1-1-1.bin'))
    const e = expected.tile
    expect([t.z, t.tx, t.ty, t.count, t.total]).toEqual([e.z, e.tx, e.ty, e.count, e.total])
    const cell = 1 / (65536 * 2 ** t.z)
    e.points.forEach((p, i) => {
      expect(Math.abs((t.x[i] ?? -1) - p.x)).toBeLessThanOrEqual(cell)
      expect(Math.abs((t.y[i] ?? -1) - p.y)).toBeLessThanOrEqual(cell)
      expect(t.topic[i]).toBe(p.topic)
      expect(t.pageIndex[i]).toBe(p.page_index)
    })
  })

  it('maps u = 0 and u = 65535 to the cell centers at the tile edges', () => {
    expect(tileToMap(1, 0, 1)).toBeCloseTo(0.5 + 0.5 / 65536 / 2, 12)
    expect(tileToMap(1, 65535, 1)).toBeLessThan(1)
  })

  it('refuses a wrong magic, version, record size or length', () => {
    const good = new Uint8Array(bin('tile-1-1-1.bin'))
    const bad = (mut: (b: Uint8Array) => Uint8Array) => () =>
      parseTile(mut(good.slice()).buffer as ArrayBuffer)
    expect(bad((b) => ((b[0] = 0x58), b))).toThrow(FormatError)
    expect(bad((b) => ((b[4] = 2), b))).toThrow(/version 2/)
    expect(bad((b) => ((b[6] = 11), b))).toThrow(/record size/)
    expect(bad((b) => b.slice(0, b.length - 1))).toThrow(/header says/)
  })

  it('reads tiles/index.json', () => {
    const idx = parseTileIndex({
      format: 'cmtile-index',
      version: 1,
      generation: 'g1',
      zmax: 7,
      cap: 8192,
      fields: ['tx', 'ty', 'count', 'total'],
      levels: { '0': [[0, 0, 8192, 935000]] },
    })
    expect(idx.zmax).toBe(7)
    expect(idx.levels['0']?.[0]).toEqual([0, 0, 8192, 935000])
    expect(() => parseTileIndex({ format: 'other' })).toThrow(FormatError)
  })
})

describe('CMPG page shards (M6)', () => {
  it('a page index gives its point id, doc id and page number (real 4,096 shard)', () => {
    const shard = PageShard.parse(bin('pages-4096-0.bin'))
    expect(shard.first).toBe(0)
    for (const p of expected.pages) {
      expect(shardOf(p.page_index)).toBe(0)
      expect(shard.get(p.page_index)).toEqual({ pointId: p.point_id, docId: p.doc_id, page: p.page })
    }
    expect(shard.get(expected.pages.length)).toBeNull()
  })

  it('a second shard starts at its first page index (shards of 4 here)', () => {
    const s0 = PageShard.parse(bin('pages-4-0.bin'))
    const s1 = PageShard.parse(bin('pages-4-1.bin'))
    expect([s0.first, s0.count, s1.first, s1.count]).toEqual([0, 4, 4, 2])
    for (const p of expected.pages) {
      const s = shardOf(p.page_index, 4) === 0 ? s0 : s1
      expect(s.get(p.page_index)?.docId).toBe(p.doc_id)
    }
    expect(s1.get(3)).toBeNull()
  })
})

describe('CMDC docs.bin', () => {
  it('finds the accession, or null for a document without one and for an unknown document', () => {
    const docs = DocTable.parse(bin('docs.bin'))
    expect(docs.count).toBe(3)
    for (const d of expected.docs) expect(docs.accession(d.doc_id)).toBe(d.accession)
    expect(docs.accession('00000000-0000-5000-8000-000000000000')).toBeNull()
  })

  it('refuses unsorted doc ids', () => {
    const b = new Uint8Array(bin('docs.bin'))
    const swapped = b.slice()
    swapped.set(b.slice(16, 48), 48)
    swapped.set(b.slice(48, 80), 16)
    expect(() => DocTable.parse(swapped.buffer as ArrayBuffer)).toThrow(/sorted/)
  })
})

describe('UUID bytes', () => {
  it('round-trips in canonical hex order', () => {
    const id = 'f0e1d2c3-b4a5-5968-8776-655443322110'
    expect(uuidToBytes(id)[0]).toBe(0xf0)
    expect(bytesToUuid(uuidToBytes(id))).toBe(id)
  })
})
