/**
 * The saved list and the recently viewed pages (plan docs/plans/saved-list-v1.md §2, §3).
 *
 * One localStorage value holds both. A browser that refuses the write keeps the list for this
 * tab only (`memoryOnly`), the same pattern as src/terms/terms.ts. Each edit sets `changed_at`;
 * a removed page stays as a tombstone for TOMBSTONE_DAYS, so an import (and a later sync) takes
 * the newest change per key and a removed page does not come back from an older file.
 */

export const KEY = 'pdf-rag.saved'
export const MAX_SAVED = 1000
export const MAX_RECENT = 50
export const TOMBSTONE_DAYS = 30
export const LIMITS = { title: 300, query: 500, note: 500, accession: 16 } as const

export type SavedItem = {
  kind: 'page'
  doc_id: string
  page: number
  accession: string | null
  title: string | null
  query: string | null
  note: string | null
  saved_at: string
  changed_at: string
  deleted?: true
}

export type RecentItem = {
  doc_id: string
  page: number
  accession: string | null
  title: string | null
  query: string | null
  viewed_at: string
}

/** What a Save button knows about a page. */
export type PageInfo = {
  doc_id: string
  page: number
  accession?: string | null
  title?: string | null
  query?: string | null
}

export type SavedState = { v: 1; saved: SavedItem[]; recent: RecentItem[] }

const EMPTY: SavedState = { v: 1, saved: [], recent: [] }
const DAY_MS = 86_400_000

let cache: SavedState | null = null
let memoryOnly = false
let clock: () => Date = () => new Date()
const listeners = new Set<() => void>()

/** Tests only: a fixed clock. */
export function setClock(next: (() => Date) | null): void {
  clock = next ?? (() => new Date())
}

/** Tests only: forget the cached state and the memory flag. */
export function resetForTests(): void {
  cache = null
  memoryOnly = false
}

export function itemKey(docId: string, page: number): string {
  return `page#${docId}#${page}`
}

function cut(s: string | null | undefined, max: number): string | null {
  if (s == null) return null
  const t = s.trim()
  return t ? t.slice(0, max) : null
}

function pruned(state: SavedState): SavedState {
  const limit = clock().getTime() - TOMBSTONE_DAYS * DAY_MS
  const saved = state.saved.filter((s) => !s.deleted || Date.parse(s.changed_at) >= limit)
  return saved.length === state.saved.length ? state : { ...state, saved }
}

function parse(raw: string | null): SavedState {
  if (!raw) return EMPTY
  try {
    const v = JSON.parse(raw) as Partial<SavedState>
    if (v && v.v === 1 && Array.isArray(v.saved) && Array.isArray(v.recent))
      return pruned({ v: 1, saved: v.saved, recent: v.recent })
  } catch {
    // an unreadable value: start empty, the next write replaces it
  }
  return EMPTY
}

export function getState(): SavedState {
  if (cache) return cache
  let raw: string | null = null
  try {
    raw = localStorage.getItem(KEY)
  } catch {
    // no storage: memory only
  }
  cache = parse(raw)
  return cache
}

function write(next: SavedState): void {
  cache = next
  try {
    localStorage.setItem(KEY, JSON.stringify(next))
  } catch {
    memoryOnly = true
  }
  for (const l of listeners) l()
}

/** True when a write failed: the list is kept for this tab only. */
export function isMemoryOnly(): boolean {
  return memoryOnly
}

/** For useSyncExternalStore: changes in this tab, and in other tabs (the storage event). */
export function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  const onStorage = (e: StorageEvent) => {
    if (e.key === KEY || e.key === null) {
      cache = null
      listener()
    }
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}

export function liveItems(state: SavedState = getState()): SavedItem[] {
  return state.saved.filter((s) => !s.deleted)
}

export function findSaved(docId: string, page: number, state: SavedState = getState()): SavedItem | null {
  return state.saved.find((s) => !s.deleted && s.doc_id === docId && s.page === page) ?? null
}

export function isFull(state: SavedState = getState()): boolean {
  return liveItems(state).length >= MAX_SAVED
}

/** The best known title and accession of a document, from the saved and the recent items. */
export function knownDoc(
  docId: string,
  state: SavedState = getState(),
): { title: string | null; accession: string | null } {
  let title: string | null = null
  let accession: string | null = null
  for (const s of [...state.saved, ...state.recent]) {
    if (s.doc_id !== docId) continue
    title ??= s.title
    accession ??= s.accession
  }
  return { title, accession }
}

/** Saves a page. False when the list is full. A page that is saved already is not changed. */
export function savePage(info: PageInfo): boolean {
  const state = getState()
  if (findSaved(info.doc_id, info.page, state)) return true
  if (isFull(state)) return false
  const now = clock().toISOString()
  const known = knownDoc(info.doc_id, state)
  const item: SavedItem = {
    kind: 'page',
    doc_id: info.doc_id,
    page: info.page,
    accession: cut(info.accession, LIMITS.accession) ?? known.accession,
    title: cut(info.title, LIMITS.title) ?? known.title,
    query: cut(info.query, LIMITS.query),
    note: null,
    saved_at: now,
    changed_at: now,
  }
  const k = itemKey(info.doc_id, info.page)
  write({ ...state, saved: [item, ...state.saved.filter((s) => itemKey(s.doc_id, s.page) !== k)] })
  return true
}

function tombstone(s: SavedItem, now: string): SavedItem {
  return {
    kind: 'page',
    doc_id: s.doc_id,
    page: s.page,
    accession: null,
    title: null,
    query: null,
    note: null,
    saved_at: s.saved_at,
    changed_at: now,
    deleted: true,
  }
}

export function removePage(docId: string, page: number): void {
  const state = getState()
  if (!findSaved(docId, page, state)) return
  const now = clock().toISOString()
  write({
    ...state,
    saved: state.saved.map((s) =>
      s.doc_id === docId && s.page === page && !s.deleted ? tombstone(s, now) : s,
    ),
  })
}

export function removeAll(): void {
  const state = getState()
  const now = clock().toISOString()
  write({ ...state, saved: state.saved.map((s) => (s.deleted ? s : tombstone(s, now))) })
}

export function setNote(docId: string, page: number, note: string): void {
  const state = getState()
  const now = clock().toISOString()
  write({
    ...state,
    saved: state.saved.map((s) =>
      s.doc_id === docId && s.page === page && !s.deleted
        ? { ...s, note: cut(note, LIMITS.note), changed_at: now }
        : s,
    ),
  })
}

/** Records a page view at the top of the recent list (one entry per page). */
export function recordView(info: PageInfo): void {
  const state = getState()
  const old = state.recent.find((r) => r.doc_id === info.doc_id && r.page === info.page)
  const known = knownDoc(info.doc_id, state)
  const item: RecentItem = {
    doc_id: info.doc_id,
    page: info.page,
    accession: cut(info.accession, LIMITS.accession) ?? old?.accession ?? known.accession,
    title: cut(info.title, LIMITS.title) ?? old?.title ?? known.title,
    query: cut(info.query, LIMITS.query) ?? old?.query ?? null,
    viewed_at: clock().toISOString(),
  }
  const rest = state.recent.filter((r) => r !== old)
  write({ ...state, recent: [item, ...rest].slice(0, MAX_RECENT) })
}

export function clearRecent(): void {
  const state = getState()
  if (state.recent.length) write({ ...state, recent: [] })
}

/**
 * Fills a missing accession from the map's document table. Only a value that is null now is
 * written, so it never changes `changed_at` (it is not an edit by the user).
 */
export function fillAccessions(lookup: (docId: string) => string | null): void {
  const state = getState()
  let changed = false
  const fill = <T extends { doc_id: string; accession: string | null; deleted?: true }>(x: T): T => {
    if (x.accession != null || x.deleted) return x
    const a = lookup(x.doc_id)
    if (!a) return x
    changed = true
    return { ...x, accession: a }
  }
  const next = { ...state, saved: state.saved.map(fill), recent: state.recent.map(fill) }
  if (changed) write(next)
}

export type MergeResult = { added: number; updated: number; removed: number; unchanged: number; left: number }

/**
 * Merges checked items (an import): per key the newest `changed_at` wins, a tombstone too; the
 * earliest `saved_at` is kept. New live items beyond MAX_SAVED are left out and counted.
 */
export function mergeItems(items: SavedItem[]): MergeResult {
  const state = getState()
  const byKey = new Map(state.saved.map((s) => [itemKey(s.doc_id, s.page), s]))
  const r: MergeResult = { added: 0, updated: 0, removed: 0, unchanged: 0, left: 0 }
  let live = liveItems(state).length
  for (const it of items) {
    const k = itemKey(it.doc_id, it.page)
    const old = byKey.get(k)
    if (old && Date.parse(old.changed_at) >= Date.parse(it.changed_at)) {
      r.unchanged++
      continue
    }
    const wasLive = old != null && !old.deleted
    if (!it.deleted && !wasLive && live >= MAX_SAVED) {
      r.left++
      continue
    }
    const savedAt = old && Date.parse(old.saved_at) < Date.parse(it.saved_at) ? old.saved_at : it.saved_at
    byKey.set(k, { ...it, saved_at: savedAt })
    if (it.deleted) {
      if (wasLive) {
        live--
        r.removed++
      } else r.unchanged++
    } else if (wasLive) r.updated++
    else {
      live++
      r.added++
    }
  }
  if (r.added || r.updated || r.removed) {
    const saved = [...byKey.values()].sort((a, b) => Date.parse(b.saved_at) - Date.parse(a.saved_at))
    write({ ...state, saved })
  }
  return r
}
