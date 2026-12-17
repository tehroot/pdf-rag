import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { FormatError } from '../src/map/formats'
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
} from '../src/map/m7formats'

/** The golden vectors of plan §4.5.1 (worker A), copied from the plan text. */
const hex = (s: string): ArrayBuffer => {
  const clean = s.replace(/\s+/g, '')
  const b = new Uint8Array(clean.length / 2)
  for (let i = 0; i < b.length; i++) b[i] = Number.parseInt(clean.slice(2 * i, 2 * i + 2), 16)
  return b.buffer
}

const CMEG = `434d45470100030000100000020000000000003f0000803f0700000001100000
ffffffff01000000020000000300000000100000ffffffffff8000cc0033`
const CMDU = `434d445501000000020000000500000003000000001000000000000002000000
050000000300000009000000001000000410000088130000`
const CMDG = `434d444701000200030000000000000001000000ffffffff0000000002000000
01000000000000000080000000800040ffff0020030000000300000000000100`
const CMDP = `434d44500100100002000000030000000123abcd00005000800000000000000a
0000000002000000f0e1d2c3b4a559688776655443322110020000000100000001000000
05000000004000400700000002000000090000000000ffff070000000400000000100000
ffff00002a000000`

describe('CMEG page edges (golden vector, 62 bytes)', () => {
  const s = EdgeShard.parse(hex(CMEG))

  it('decodes the header', () => {
    expect([s.k, s.first, s.count, s.lo, s.hi]).toEqual([3, 4096, 2, 0.5, 1])
  })

  it('gives the neighbors with decoded similarity; an empty slot is left out', () => {
    const e = s.edgesOf(4096)
    expect(e.map((x) => x.page)).toEqual([7, 4097])
    expect(e[0]?.similarity).toBeCloseTo(1.0, 3)
    expect(e[1]?.similarity).toBeCloseTo(0.5 + (128 * 0.5) / 255, 6)
    const f = s.edgesOf(4097)
    expect(f.map((x) => x.page)).toEqual([1, 2, 3])
    expect(f.map((x) => Math.round(x.similarity * 1000) / 1000)).toEqual([0.9, 0.5, 0.6])
    expect(s.edgesOf(4098)).toEqual([])
  })

  it('gives the duplicate group, or null for a unique page', () => {
    expect(s.dupGroupOf(4096)).toBe(4096)
    expect(s.dupGroupOf(4097)).toBeNull()
  })
})

describe('CMDU duplicate groups (golden vector, 56 bytes)', () => {
  const g = DupGroups.parse(hex(CMDU))
  it('lists the members of each group; an unknown id gives []', () => {
    expect(g.count).toBe(2)
    expect(g.membersOf(3)).toEqual([3, 9])
    expect(g.membersOf(4096)).toEqual([4096, 4100, 5000])
    expect(g.membersOf(5)).toEqual([])
  })
})

describe('CMDG document relations (golden vector, 64 bytes)', () => {
  const d = DocGraph.parse(hex(CMDG))
  it('decodes the slots, strength and shared duplicate groups', () => {
    expect([d.m, d.count]).toEqual([2, 3])
    expect(d.relatedOf(0)).toEqual([{ doc: 1, strength: 0x8000 / 65535, dup: 3 }])
    expect(d.relatedOf(1)).toEqual([
      { doc: 0, strength: 0x8000 / 65535, dup: 3 },
      { doc: 2, strength: 0x4000 / 65535, dup: 0 },
    ])
    expect(d.relatedOf(2)).toEqual([
      { doc: 1, strength: 1, dup: 0 },
      { doc: 0, strength: 0x2000 / 65535, dup: 1 },
    ])
    expect(d.relatedOf(3)).toEqual([])
  })
})

describe('CMDP document paths (golden vector, 112 bytes)', () => {
  const p = DocPathShard.parse(hex(CMDP))
  it('gives the pages of a document in page order, with map positions and topics', () => {
    expect(hex(CMDP).byteLength).toBe(112)
    expect([p.docs, p.records]).toEqual([2, 3])
    expect(p.pathOf('0123abcd-0000-5000-8000-00000000000a')).toEqual([
      { page: 1, pageIndex: 5, x: 16384 / 65535, y: 16384 / 65535, topic: 7 },
      { page: 2, pageIndex: 9, x: 0, y: 1, topic: 7 },
    ])
    expect(p.pathOf('f0e1d2c3-b4a5-5968-8776-655443322110')).toEqual([
      { page: 4, pageIndex: 4096, x: 1, y: 0, topic: 42 },
    ])
    expect(p.pathOf('00000000-0000-5000-8000-000000000000')).toBeNull()
  })

  it('names the shard by the first byte of the doc_id', () => {
    expect(docPathShard('F0e1d2c3-b4a5-5968-8776-655443322110')).toBe('f0')
  })
})

describe('every reader refuses a damaged file', () => {
  it.each([
    ['CMEG', CMEG, (b: ArrayBuffer) => EdgeShard.parse(b)],
    ['CMDU', CMDU, (b: ArrayBuffer) => DupGroups.parse(b)],
    ['CMDG', CMDG, (b: ArrayBuffer) => DocGraph.parse(b)],
    ['CMDP', CMDP, (b: ArrayBuffer) => DocPathShard.parse(b)],
  ])('%s: bad magic, bad version, wrong length', (_, h, parse) => {
    const good = new Uint8Array(hex(h))
    const badMagic = good.slice()
    badMagic[0] = 0x58
    expect(() => parse(badMagic.buffer)).toThrow(FormatError)
    const badVersion = good.slice()
    badVersion[4] = 2
    expect(() => parse(badVersion.buffer)).toThrow(/version 2/)
    expect(() => parse(good.slice(0, good.length - 1).buffer)).toThrow(FormatError)
  })

  it('topic_graph.json needs cmtopicgraph v1', () => {
    expect(() => parseTopicGraph({ format: 'other' })).toThrow(FormatError)
    const g = parseTopicGraph({
      format: 'cmtopicgraph',
      version: 1,
      generation: 'g1',
      k: 10,
      nodes: [],
      links: [],
    })
    expect(g.generation).toBe('g1')
  })
})

describe('the synthetic t0 M7 files (worker A encoders) through these readers', () => {
  const dir = new URL('../e2e/fixtures/map/t0/', import.meta.url)
  const bin = (name: string): ArrayBuffer => {
    const b = readFileSync(new URL(name, dir))
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
  }

  it('docpaths: the fixture document has its 15 pages in page order, page 1 at (0.60, 0.35)', () => {
    const doc = '0a0b0c0d-1111-5222-8333-444455556666'
    const path = DocPathShard.parse(bin(`docpaths/${docPathShard(doc)}.bin`)).pathOf(doc)
    expect(path?.map((p) => p.page)).toEqual(Array.from({ length: 15 }, (_, i) => i + 1))
    expect(path?.[0]?.x).toBeCloseTo(0.6, 4)
    expect(path?.[0]?.y).toBeCloseTo(0.35, 4)
    expect(path?.[0]?.pageIndex).toBe(489)
  })

  it('edges: every page has 10 distinct neighbors with similarity in [0.5, 1], high first', () => {
    const s = EdgeShard.parse(bin('edges/0.bin'))
    expect([s.k, s.first, s.count]).toEqual([10, 0, 600])
    for (const i of [0, 74, 275, 489, 599]) {
      const e = s.edgesOf(i)
      expect(e).toHaveLength(10)
      expect(new Set(e.map((x) => x.page)).size).toBe(10)
      expect(e.every((x) => x.similarity >= 0.5 && x.similarity <= 1)).toBe(true)
      expect(e.map((x) => x.similarity)).toEqual([...e.map((x) => x.similarity)].sort((a, b) => b - a))
    }
  })

  it('dup groups, doc graph and topic graph agree with the rest of t0', () => {
    const g = DupGroups.parse(bin('dup_groups.bin'))
    expect(g.count).toBe(2)
    const d = DocGraph.parse(bin('doc_graph.bin'))
    expect(d.count).toBe(40) // = the entries of docs.bin
    const tg = parseTopicGraph(JSON.parse(readFileSync(new URL('topic_graph.json', dir), 'utf8')))
    expect(tg.nodes).toHaveLength(8)
    expect(tg.links.every((l) => l.a < l.b)).toBe(true)
  })
})

describe('relations.json (cmrelations v1)', () => {
  it('lists only the kinds with a format and version this app reads', async () => {
    const { parseRelations } = await import('../src/map/data')
    const real = JSON.parse(
      readFileSync(new URL('../e2e/fixtures/map/t0/relations.json', import.meta.url), 'utf8'),
    )
    expect(Object.keys(parseRelations(real)?.files ?? {}).sort()).toEqual([
      'doc_graph',
      'docpaths',
      'dup_groups',
      'edges',
      'names',
      'pagescores',
      'pagetypes',
      'topic_graph',
    ])
    const future = { ...real, files: { ...real.files, edges: { ...real.files.edges, version: 2 } } }
    expect(parseRelations(future)?.files.edges).toBeUndefined()
    expect(parseRelations({ format: 'other' })).toBeNull()
  })
})

describe('CMPO page positions (golden vector, 32 bytes)', () => {
  const CMPO = '434d504f0100080000100000020000000040ffbf07000000ffff0000c6030000'
  const p = PositionShard.parse(hex(CMPO))

  it('decodes the header and the positions by page index', () => {
    expect([p.first, p.count]).toEqual([4096, 2])
    expect(p.positionOf(4096)).toEqual({ x: 16384 / 65535, y: 49151 / 65535, topic: 7 })
    expect(p.positionOf(4097)).toEqual({ x: 1, y: 0, topic: 966 })
    expect(p.positionOf(4098)).toBeNull()
    expect(p.positionOf(4095)).toBeNull()
  })

  it('refuses a wrong record size or length', () => {
    const b = new Uint8Array(hex(CMPO))
    const size = b.slice()
    size[6] = 16
    expect(() => PositionShard.parse(size.buffer)).toThrow(/record size/)
    expect(() => PositionShard.parse(b.slice(0, 31).buffer)).toThrow(FormatError)
  })
})

/**
 * Page-type add-on (plan page-type-v1 §5.1). Golden vectors from mapbuild/formats.py:
 * encode_pagetypes_shard(65536, [4 | 1 << 8 | 1 << 15, 1 | 1 << 11, 0]) and
 * encode_pagescores_shard(4096, [[0, 255, 1, ..., 9, 128], [10, ..., 21]]).
 */
const CMPT = '434d5054010002000000010003000000048101080000'
const CMPS = '434d505301000c00001000000200000000ff010203040506070809800a0b0c0d0e0f101112131415'

describe('CMPT page types (golden vector, 22 bytes)', () => {
  const t = PageTypeShard.parse(hex(CMPT))
  it('decodes the header and the u16 field by page index', () => {
    expect([t.first, t.count]).toEqual([65536, 3])
    expect(t.fieldOf(65536)).toBe(4 | (1 << 8) | (1 << 15))
    expect(t.fieldOf(65537)).toBe(1 | (1 << 11))
    expect(t.fieldOf(65538)).toBe(0)
    expect(t.fieldOf(65539)).toBeNull()
    expect(t.fieldOf(65535)).toBeNull()
  })
})

describe('CMPS page scores (golden vector, 40 bytes)', () => {
  const s = PageScoreShard.parse(hex(CMPS))
  it('decodes the header and the 12 scores (byte / 255) by page index', () => {
    expect([s.first, s.count]).toEqual([4096, 2])
    expect(s.scoresOf(4096)).toEqual([0, 255, 1, 2, 3, 4, 5, 6, 7, 8, 9, 128].map((b) => b / 255))
    expect(s.scoresOf(4097)).toEqual(Array.from({ length: 12 }, (_, i) => (10 + i) / 255))
    expect(s.scoresOf(4098)).toBeNull()
  })
})

describe('the page-type readers refuse a damaged file', () => {
  it.each([
    ['CMPT', CMPT, (b: ArrayBuffer) => PageTypeShard.parse(b)],
    ['CMPS', CMPS, (b: ArrayBuffer) => PageScoreShard.parse(b)],
  ])('%s: bad magic, bad version, wrong record size, wrong length', (_, h, parse) => {
    const good = new Uint8Array(hex(h))
    const badMagic = good.slice()
    badMagic[0] = 0x58
    expect(() => parse(badMagic.buffer)).toThrow(FormatError)
    const badVersion = good.slice()
    badVersion[4] = 2
    expect(() => parse(badVersion.buffer)).toThrow(/version 2/)
    const badSize = good.slice()
    badSize[6] = 4
    expect(() => parse(badSize.buffer)).toThrow(/record size 4/)
    expect(() => parse(good.slice(0, good.length - 1).buffer)).toThrow(FormatError)
    expect(() => parse(new Uint8Array([...good, 0]).buffer)).toThrow(FormatError)
  })

  it('a CMPS file is not read as CMPT', () => {
    expect(() => PageTypeShard.parse(hex(CMPS))).toThrow(/not a CMPT file/)
  })
})

describe('the synthetic t0 page-type files (mapbuild encoders) through these readers', () => {
  const dir = new URL('../e2e/fixtures/map/t0/', import.meta.url)
  const bin = (name: string): ArrayBuffer => {
    const b = readFileSync(new URL(name, dir))
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
  }
  const rel = JSON.parse(readFileSync(new URL('relations.json', dir), 'utf8'))

  it('relations.json lists the shard sizes; the shards cover the 600 pages in order', async () => {
    const { parseRelations } = await import('../src/map/data')
    const files = parseRelations(rel)!.files
    expect(files.pagetypes).toMatchObject({ pagesPerShard: 256, shards: 3, typeVersion: 1 })
    expect(files.pagescores).toMatchObject({ pagesPerShard: 128, shards: 5, typeVersion: 1 })
    expect(files.names).toMatchObject({ path: 'names.json', typeVersion: 1 })
    const t = [0, 1, 2].map((i) => PageTypeShard.parse(bin(`pagetypes/${i}.bin`)))
    expect(t.map((x) => [x.first, x.count])).toEqual([
      [0, 256],
      [256, 256],
      [512, 88],
    ])
    const s = [0, 1, 2, 3, 4].map((i) => PageScoreShard.parse(bin(`pagescores/${i}.bin`)))
    expect(s.map((x) => x.first)).toEqual([0, 128, 256, 384, 512])
  })

  it('page 489 (the e2e page): code, flags tables and bad text layer; code scores highest', () => {
    expect(PageTypeShard.parse(bin('pagetypes/1.bin')).fieldOf(489)).toBe(4 | (1 << 8) | (1 << 15))
    const sc = PageScoreShard.parse(bin('pagescores/3.bin')).scoresOf(489)!
    expect(sc[3]).toBeCloseTo(232 / 255)
    expect(Math.max(...sc)).toBe(sc[3])
  })

  it('a sharded page-type kind without pages_per_shard is left out', async () => {
    const { parseRelations } = await import('../src/map/data')
    const { pages_per_shard: _, ...noSize } = rel.files.pagetypes
    const r = parseRelations({ ...rel, files: { ...rel.files, pagetypes: noSize } })
    expect(r?.files.pagetypes).toBeUndefined()
    expect(r?.files.pagescores).toBeDefined()
  })
})
