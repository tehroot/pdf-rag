/**
 * The exports of the saved list (plan docs/plans/saved-list-v1.md §4). Each is built in the
 * browser from the store; no request goes to the server. A document is named by its title and
 * its accession (from the PDF file name); no export invents an author, a date or an outside link.
 */
import type { SavedItem } from './store'

export type ExportFormat = 'csv' | 'json' | 'md' | 'ris' | 'bib'

export const EXPORTS: { format: ExportFormat; label: string; ext: string; type: string }[] = [
  { format: 'csv', label: 'CSV', ext: 'csv', type: 'text/csv' },
  { format: 'json', label: 'JSON', ext: 'json', type: 'application/json' },
  { format: 'md', label: 'Markdown', ext: 'md', type: 'text/markdown' },
  { format: 'ris', label: 'RIS', ext: 'ris', type: 'application/x-research-info-systems' },
  { format: 'bib', label: 'BibTeX', ext: 'bib', type: 'application/x-bibtex' },
]

export const FILE_FORMAT = 'pdf-rag.saved-list'
export const FILE_VERSION = 1

/** The stable link of a page: the page view, with no search and no highlight. */
export function pageLink(origin: string, it: { doc_id: string; page: number }): string {
  return `${origin}/page/${it.doc_id}/${it.page}`
}

export type DocGroup = { doc_id: string; accession: string | null; title: string | null; pages: SavedItem[] }

/** Live items grouped by document: groups by their newest save, pages in page order. */
export function groupByDoc(items: SavedItem[]): DocGroup[] {
  const groups = new Map<string, DocGroup & { newest: number }>()
  for (const it of items) {
    if (it.deleted) continue
    const g = groups.get(it.doc_id) ?? {
      doc_id: it.doc_id,
      accession: null,
      title: null,
      pages: [],
      newest: 0,
    }
    g.accession ??= it.accession
    g.title ??= it.title
    g.pages.push(it)
    g.newest = Math.max(g.newest, Date.parse(it.saved_at))
    groups.set(it.doc_id, g)
  }
  return [...groups.values()]
    .sort((a, b) => b.newest - a.newest)
    .map(({ newest: _n, ...g }) => ({ ...g, pages: g.pages.sort((a, b) => a.page - b.page) }))
}

export function docName(g: { accession: string | null; title: string | null }): string {
  return g.title ?? g.accession ?? 'Untitled document'
}

function oneLine(s: string | null): string {
  return (s ?? '').replace(/[\r\n\t]+/g, ' ').trim()
}

// ---- CSV (RFC 4180) --------------------------------------------------------------------------

/** A cell: quoted when needed; a leading = + - @ is made text, so a spreadsheet runs no formula. */
function csvCell(v: string | number | null): string {
  let s = v == null ? '' : String(v)
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function toCsv(items: SavedItem[], origin: string): string {
  const head = ['accession', 'title', 'page', 'link', 'query', 'note', 'saved_at']
  const rows = groupByDoc(items).flatMap((g) =>
    g.pages.map((p) => [g.accession, g.title, p.page, pageLink(origin, p), p.query, p.note, p.saved_at]),
  )
  return [head, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n'
}

// ---- JSON (the import format) ----------------------------------------------------------------

/** All items, tombstones included, so that an import also carries the removals. */
export function toJson(items: SavedItem[], exportedAt: string): string {
  return (
    JSON.stringify({ format: FILE_FORMAT, version: FILE_VERSION, exported_at: exportedAt, items }, null, 2) +
    '\n'
  )
}

// ---- Markdown --------------------------------------------------------------------------------

function mdText(s: string): string {
  return oneLine(s).replace(/([\\`*_[\]<>#|])/g, '\\$1')
}

export function toMarkdown(items: SavedItem[], origin: string): string {
  const out = ['# Saved pages', '']
  for (const g of groupByDoc(items)) {
    const name = g.title && g.accession ? `${g.accession}: ${g.title}` : docName(g)
    out.push(`## ${mdText(name)}`, '')
    for (const p of g.pages) {
      const extra = [p.note ? mdText(p.note) : null, p.query ? `search: ${mdText(p.query)}` : null]
        .filter(Boolean)
        .join(' · ')
      out.push(`- [Page ${p.page}](${pageLink(origin, p)})${extra ? ` · ${extra}` : ''}`)
    }
    out.push('')
  }
  return out.join('\n')
}

// ---- RIS -------------------------------------------------------------------------------------

function pagesNote(g: DocGroup): string {
  const list = `Saved pages: ${g.pages.map((p) => p.page).join(', ')}.`
  const notes = g.pages.filter((p) => p.note).map((p) => `Page ${p.page}: ${oneLine(p.note)}`)
  return [list, ...notes].join(' ')
}

export function toRis(items: SavedItem[], origin: string): string {
  const out: string[] = []
  for (const g of groupByDoc(items)) {
    out.push('TY  - RPRT')
    out.push(`TI  - ${oneLine(docName(g))}`)
    if (g.accession) out.push(`AN  - ${g.accession}`)
    out.push(`UR  - ${pageLink(origin, g.pages[0]!)}`)
    out.push(`N1  - ${pagesNote(g)}`)
    out.push('ER  - ', '')
  }
  return out.join('\r\n')
}

// ---- BibTeX ----------------------------------------------------------------------------------

function bibText(s: string): string {
  return oneLine(s)
    .replace(/\\/g, '\\textbackslash{}')
    .replace(/[{}]/g, '')
    .replace(/([&%$#_])/g, '\\$1')
    .replace(/~/g, '\\textasciitilde{}')
    .replace(/\^/g, '\\textasciicircum{}')
}

export function toBibtex(items: SavedItem[], origin: string): string {
  const used = new Set<string>()
  const out: string[] = []
  for (const g of groupByDoc(items)) {
    let key = g.accession ?? `doc-${g.doc_id.slice(0, 8)}`
    for (let n = 2; used.has(key); n++) key = `${g.accession ?? `doc-${g.doc_id.slice(0, 8)}`}-${n}`
    used.add(key)
    const fields = [
      `  title = {${bibText(docName(g))}}`,
      g.accession ? `  number = {${g.accession}}` : null,
      `  url = {${pageLink(origin, g.pages[0]!)}}`,
      `  note = {${bibText(pagesNote(g))}}`,
    ].filter(Boolean)
    out.push(`@techreport{${key},`, fields.join(',\n'), '}', '')
  }
  return out.join('\n')
}

export function buildExport(format: ExportFormat, all: SavedItem[], origin: string, now: Date): string {
  const live = all.filter((s) => !s.deleted)
  switch (format) {
    case 'csv':
      return toCsv(live, origin)
    case 'json':
      return toJson(all, now.toISOString())
    case 'md':
      return toMarkdown(live, origin)
    case 'ris':
      return toRis(live, origin)
    case 'bib':
      return toBibtex(live, origin)
  }
}

export function exportFileName(format: ExportFormat, now: Date): string {
  const ext = EXPORTS.find((e) => e.format === format)!.ext
  return `saved-pages-${now.toISOString().slice(0, 10)}.${ext}`
}
