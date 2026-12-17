/**
 * The JSON import (plan docs/plans/saved-list-v1.md §4.1). The file is untrusted: each item is
 * checked, a bad item is skipped and counted, and nothing in it is shown as HTML.
 */
import { FILE_FORMAT, FILE_VERSION } from './format'
import { LIMITS, MAX_SAVED, TOMBSTONE_DAYS, type SavedItem } from './store'

export const MAX_FILE_BYTES = 2 * 1024 * 1024
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const ACCESSION = /^[A-Z]{2,4}[0-9]{4,8}$/
const MAX_PAGE = 100_000
const MAX_ITEMS = MAX_SAVED + 1000 // live items plus tombstones

export type ParsedFile = { items: SavedItem[]; skipped: number } | { error: string }

const NOT_A_LIST = 'This file is not a saved-list export (JSON).'

function text(v: unknown, max: number): string | null | undefined {
  if (v == null) return null
  if (typeof v !== 'string' || v.length > max) return undefined
  return v.trim() || null
}

function time(v: unknown): string | undefined {
  if (typeof v !== 'string' || v.length > 40) return undefined
  const t = Date.parse(v)
  return Number.isNaN(t) ? undefined : new Date(t).toISOString()
}

function item(v: unknown, now: number): SavedItem | null {
  if (typeof v !== 'object' || v === null) return null
  const o = v as Record<string, unknown>
  if (o.kind !== 'page' || typeof o.doc_id !== 'string' || !UUID.test(o.doc_id)) return null
  if (typeof o.page !== 'number' || !Number.isInteger(o.page) || o.page < 1 || o.page > MAX_PAGE) return null
  const savedAt = time(o.saved_at)
  const changedAt = time(o.changed_at ?? o.saved_at)
  if (!savedAt || !changedAt || Date.parse(changedAt) > now + 86_400_000) return null
  if (o.deleted === true) {
    if (Date.parse(changedAt) < now - TOMBSTONE_DAYS * 86_400_000) return null
    return {
      kind: 'page',
      doc_id: o.doc_id,
      page: o.page,
      accession: null,
      title: null,
      query: null,
      note: null,
      saved_at: savedAt,
      changed_at: changedAt,
      deleted: true,
    }
  }
  if (o.deleted !== undefined && o.deleted !== false) return null
  const accession = text(o.accession, LIMITS.accession)
  const title = text(o.title, LIMITS.title)
  const query = text(o.query, LIMITS.query)
  const note = text(o.note, LIMITS.note)
  if (accession === undefined || title === undefined || query === undefined || note === undefined) return null
  if (accession !== null && !ACCESSION.test(accession)) return null
  return {
    kind: 'page',
    doc_id: o.doc_id,
    page: o.page,
    accession,
    title,
    query,
    note,
    saved_at: savedAt,
    changed_at: changedAt,
  }
}

/** Reads the text of an export file. `now` is in ms (the browser clock). */
export function parseExport(raw: string, now: number): ParsedFile {
  if (raw.length > MAX_FILE_BYTES) return { error: 'This file is too large (more than 2 MB).' }
  let v: unknown
  try {
    v = JSON.parse(raw)
  } catch {
    return { error: NOT_A_LIST }
  }
  const o = v as Record<string, unknown> | null
  if (!o || o.format !== FILE_FORMAT || !Array.isArray(o.items)) return { error: NOT_A_LIST }
  if (o.version !== FILE_VERSION) return { error: 'This export is from a newer version of the site.' }
  if (o.items.length > MAX_ITEMS) return { error: 'This file has too many items.' }
  const items: SavedItem[] = []
  let skipped = 0
  for (const x of o.items) {
    const it = item(x, now)
    if (it) items.push(it)
    else skipped++
  }
  return { items, skipped }
}
