// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { buildExport, groupByDoc, toBibtex, toCsv, toMarkdown, toRis } from '../src/saved/format'
import { parseExport } from '../src/saved/importFile'
import {
  KEY,
  MAX_RECENT,
  MAX_SAVED,
  clearRecent,
  fillAccessions,
  findSaved,
  getState,
  isMemoryOnly,
  liveItems,
  mergeItems,
  recordView,
  removeAll,
  removePage,
  resetForTests,
  savePage,
  setClock,
  setNote,
  subscribe,
  type SavedItem,
} from '../src/saved/store'

const D1 = '0193f6a2-7b5c-7d3e-9f10-000000000001'
const D2 = '0193f6a2-7b5c-7d3e-9f10-000000000002'
const ORIGIN = 'https://site.example'
let now = Date.parse('2026-12-17T10:00:00Z')

function at(iso: string) {
  now = Date.parse(iso)
}

function item(over: Partial<SavedItem> = {}): SavedItem {
  return {
    kind: 'page',
    doc_id: D1,
    page: 1,
    accession: 'ADA459530',
    title: 'Infrared detectors',
    query: 'infrared',
    note: null,
    saved_at: '2026-12-17T10:00:00.000Z',
    changed_at: '2026-12-17T10:00:00.000Z',
    ...over,
  }
}

beforeEach(() => {
  localStorage.clear()
  resetForTests()
  at('2026-12-17T10:00:00Z')
  setClock(() => new Date(now))
})

afterEach(() => {
  setClock(null)
  vi.restoreAllMocks()
})

describe('the store', () => {
  it('saves a page once, with its document and search, and keeps it in localStorage', () => {
    expect(savePage({ doc_id: D1, page: 3, accession: 'ADA459530', title: ' Infrared ', query: 'ir' })).toBe(
      true,
    )
    expect(savePage({ doc_id: D1, page: 3 })).toBe(true)
    const s = getState()
    expect(liveItems(s)).toHaveLength(1)
    expect(s.saved[0]).toMatchObject({ kind: 'page', page: 3, title: 'Infrared', query: 'ir', note: null })
    expect(s.saved[0]!.changed_at).toBe('2026-12-17T10:00:00.000Z')
    expect(JSON.parse(localStorage.getItem(KEY)!).saved).toHaveLength(1)
  })

  it('a save with no name takes the name already known for the document', () => {
    savePage({ doc_id: D1, page: 1, accession: 'ADA459530', title: 'Infrared' })
    savePage({ doc_id: D1, page: 9 })
    expect(findSaved(D1, 9)).toMatchObject({ accession: 'ADA459530', title: 'Infrared' })
  })

  it('a remove leaves a tombstone that is dropped after 30 days', () => {
    savePage({ doc_id: D1, page: 1 })
    at('2026-12-18T10:00:00Z')
    removePage(D1, 1)
    expect(findSaved(D1, 1)).toBeNull()
    expect(getState().saved[0]).toMatchObject({
      deleted: true,
      changed_at: '2026-12-18T10:00:00.000Z',
      title: null,
    })
    at('2027-01-18T10:00:00Z')
    resetForTests()
    expect(getState().saved).toHaveLength(0)
  })

  it('a removed page can be saved again', () => {
    savePage({ doc_id: D1, page: 1 })
    removePage(D1, 1)
    savePage({ doc_id: D1, page: 1 })
    expect(getState().saved).toHaveLength(1)
    expect(findSaved(D1, 1)).not.toBeNull()
  })

  it('refuses a save at the cap; tombstones do not count', () => {
    for (let p = 1; p <= MAX_SAVED; p++) savePage({ doc_id: D1, page: p })
    expect(savePage({ doc_id: D2, page: 1 })).toBe(false)
    removePage(D1, 1)
    expect(savePage({ doc_id: D2, page: 1 })).toBe(true)
  })

  it('a note sets changed_at; Remove all leaves only tombstones', () => {
    savePage({ doc_id: D1, page: 1 })
    at('2026-12-17T11:00:00Z')
    setNote(D1, 1, '  see figure 3  ')
    expect(findSaved(D1, 1)).toMatchObject({ note: 'see figure 3', changed_at: '2026-12-17T11:00:00.000Z' })
    removeAll()
    expect(liveItems()).toHaveLength(0)
    expect(getState().saved.every((s) => s.deleted)).toBe(true)
  })

  it('recently viewed: one entry per page, newest first, at most 50', () => {
    recordView({ doc_id: D1, page: 1, title: 'Infrared', query: 'ir' })
    recordView({ doc_id: D1, page: 2 })
    recordView({ doc_id: D1, page: 1 })
    const r = getState().recent
    expect(r.map((x) => x.page)).toEqual([1, 2])
    expect(r[0]).toMatchObject({ title: 'Infrared', query: 'ir' }) // kept from the first view
    for (let p = 10; p < 100; p++) recordView({ doc_id: D2, page: p })
    expect(getState().recent).toHaveLength(MAX_RECENT)
    clearRecent()
    expect(getState().recent).toHaveLength(0)
  })

  it('fills a missing accession without a change time', () => {
    savePage({ doc_id: D1, page: 1 })
    recordView({ doc_id: D2, page: 4 })
    at('2026-12-17T12:00:00Z')
    fillAccessions((id) => (id === D1 ? 'ADA000001' : id === D2 ? 'ADB000002' : null))
    expect(findSaved(D1, 1)).toMatchObject({ accession: 'ADA000001', changed_at: '2026-12-17T10:00:00.000Z' })
    expect(getState().recent[0]!.accession).toBe('ADB000002')
  })

  it('keeps the list in memory when the browser refuses the write', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    savePage({ doc_id: D1, page: 1 })
    expect(isMemoryOnly()).toBe(true)
    expect(findSaved(D1, 1)).not.toBeNull()
  })

  it('reads again when another tab changes the value', () => {
    const seen = vi.fn()
    const off = subscribe(seen)
    getState()
    localStorage.setItem(KEY, JSON.stringify({ v: 1, saved: [item()], recent: [] }))
    window.dispatchEvent(new StorageEvent('storage', { key: KEY }))
    expect(seen).toHaveBeenCalled()
    expect(findSaved(D1, 1)).not.toBeNull()
    off()
  })

  it('an unreadable value starts an empty list', () => {
    localStorage.setItem(KEY, '{not json')
    expect(getState().saved).toEqual([])
  })
})

describe('merge (the import)', () => {
  it('the newest change per page wins, a tombstone too; the first save time is kept', () => {
    savePage({ doc_id: D1, page: 1 })
    savePage({ doc_id: D1, page: 2 })
    const r = mergeItems([
      item({
        page: 1,
        note: 'newer',
        saved_at: '2026-12-01T00:00:00.000Z',
        changed_at: '2026-12-17T11:00:00.000Z',
      }),
      item({ page: 2, deleted: true, changed_at: '2026-12-17T11:00:00.000Z' }),
      item({ page: 3, changed_at: '2026-12-17T09:00:00.000Z' }),
      item({ page: 1, note: 'older', changed_at: '2026-12-17T09:00:00.000Z' }),
    ])
    expect(r).toEqual({ added: 1, updated: 1, removed: 1, unchanged: 1, left: 0 })
    expect(findSaved(D1, 1)).toMatchObject({ note: 'newer', saved_at: '2026-12-01T00:00:00.000Z' })
    expect(findSaved(D1, 2)).toBeNull()
    expect(findSaved(D1, 3)).not.toBeNull()
  })

  it('an old file does not bring back a removed page', () => {
    savePage({ doc_id: D1, page: 1 })
    at('2026-12-17T12:00:00Z')
    removePage(D1, 1)
    expect(mergeItems([item({ changed_at: '2026-12-17T10:00:00.000Z' })]).unchanged).toBe(1)
    expect(findSaved(D1, 1)).toBeNull()
  })

  it('leaves out new pages beyond the cap and counts them', () => {
    for (let p = 1; p < MAX_SAVED; p++) savePage({ doc_id: D1, page: p })
    const r = mergeItems([item({ doc_id: D2, page: 1 }), item({ doc_id: D2, page: 2 })])
    expect(r.added).toBe(1)
    expect(r.left).toBe(1)
  })
})

describe('parseExport', () => {
  const file = (items: unknown[], over: object = {}) =>
    JSON.stringify({ format: 'pdf-rag.saved-list', version: 1, exported_at: 'x', items, ...over })

  it('refuses a file that is not an export', () => {
    expect(parseExport('{', now)).toEqual({ error: 'This file is not a saved-list export (JSON).' })
    expect(parseExport('{"items":[]}', now)).toHaveProperty('error')
    expect(parseExport(file([], { version: 2 }), now)).toEqual({
      error: 'This export is from a newer version of the site.',
    })
  })

  it('skips bad items and keeps good ones', () => {
    const r = parseExport(
      file([
        item(),
        item({ doc_id: 'not-a-uuid' }),
        item({ page: 0 }),
        item({ page: 100_001 }),
        { ...item(), title: 'x'.repeat(301) },
        { ...item(), accession: 'ada1' },
        { ...item(), changed_at: '2027-06-01T00:00:00Z' }, // in the future
        { ...item(), note: 5 },
        { ...item(), kind: 'doc' },
        item({ page: 7, deleted: true, changed_at: '2026-12-16T00:00:00.000Z', title: 'ignored' }),
        item({ page: 8, deleted: true, changed_at: '2026-10-01T00:00:00.000Z' }), // older than 30 days
      ]),
      now,
    )
    if ('error' in r) throw new Error(r.error)
    expect(r.items.map((i) => i.page)).toEqual([1, 7])
    expect(r.items[1]).toMatchObject({ deleted: true, title: null })
    expect(r.skipped).toBe(9)
  })

  it('a JSON export reads back to the same items', () => {
    const items = [item(), item({ page: 2, deleted: true, title: null, accession: null, query: null })]
    const r = parseExport(buildExport('json', items, ORIGIN, new Date(now)), now)
    if ('error' in r) throw new Error(r.error)
    expect(r.items).toEqual(items)
  })
})

describe('the exports', () => {
  const items = [
    item({ page: 12, note: 'Fig. 3, "cooled"', saved_at: '2026-12-17T10:00:00.000Z' }),
    item({ page: 3, saved_at: '2026-12-17T09:00:00.000Z' }),
    item({
      doc_id: D2,
      page: 1,
      accession: null,
      title: null,
      query: '=HYPERLINK("x")',
      saved_at: '2026-12-16T00:00:00.000Z',
    }),
    item({ page: 5, deleted: true }),
  ]

  it('groups pages by document, newest document first, pages in order, no tombstones', () => {
    const g = groupByDoc(items)
    expect(g.map((x) => x.doc_id)).toEqual([D1, D2])
    expect(g[0]!.pages.map((p) => p.page)).toEqual([3, 12])
  })

  it('CSV: quoted cells, no formula, links to the page view', () => {
    const live = items.filter((i) => !i.deleted)
    expect(toCsv(live, ORIGIN).split('\r\n')).toEqual([
      'accession,title,page,link,query,note,saved_at',
      `ADA459530,Infrared detectors,3,${ORIGIN}/page/${D1}/3,infrared,,2026-12-17T09:00:00.000Z`,
      `ADA459530,Infrared detectors,12,${ORIGIN}/page/${D1}/12,infrared,"Fig. 3, ""cooled""",2026-12-17T10:00:00.000Z`,
      `,,1,${ORIGIN}/page/${D2}/1,"'=HYPERLINK(""x"")",,2026-12-16T00:00:00.000Z`,
      '',
    ])
  })

  it('Markdown: one heading per document, escaped text', () => {
    const md = toMarkdown(
      items.filter((i) => !i.deleted),
      ORIGIN,
    )
    expect(md).toContain('## ADA459530: Infrared detectors')
    expect(md).toContain(`- [Page 12](${ORIGIN}/page/${D1}/12) · Fig. 3, "cooled" · search: infrared`)
    expect(md).toContain('## Untitled document')
    expect(toMarkdown([item({ title: 'a [b] *c*' })], ORIGIN)).toContain('## ADA459530: a \\[b\\] \\*c\\*')
  })

  it('RIS: one report record per document', () => {
    const ris = toRis(
      items.filter((i) => !i.deleted),
      ORIGIN,
    ).split('\r\n')
    expect(ris.slice(0, 6)).toEqual([
      'TY  - RPRT',
      'TI  - Infrared detectors',
      'AN  - ADA459530',
      `UR  - ${ORIGIN}/page/${D1}/3`,
      'N1  - Saved pages: 3, 12. Page 12: Fig. 3, "cooled"',
      'ER  - ',
    ])
    expect(ris).toContain('TI  - Untitled document')
  })

  it('BibTeX: escaped fields, unique keys', () => {
    const bib = toBibtex(
      [
        item({ title: '50% of {x} & y_z' }),
        item({ doc_id: D2, page: 2, title: 'Other' }),
        item({ doc_id: '0193f6a2-0000-7000-8000-000000000003', accession: null, title: null }),
      ],
      ORIGIN,
    )
    expect(bib).toContain(
      '@techreport{ADA459530,\n  title = {50\\% of x \\& y\\_z},\n  number = {ADA459530},',
    )
    expect(bib).toContain('@techreport{ADA459530-2,')
    expect(bib).toContain('@techreport{doc-0193f6a2,')
  })
})
