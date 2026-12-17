/**
 * The return from a page view to its results: the same search URL (depth, mode, view, map) and
 * the same scroll position. The search URL goes in the router state of the result link
 * (PageState.back); the scroll position goes in one sessionStorage slot, written at the click
 * and used once when the results mount again. Without storage there is no restore and no error.
 */

const KEY = 'pdf-rag.return'
/** The map view in the URL: it changes while the person moves the map, not the list. */
const MAP_VIEW = ['mx', 'my', 'mz']

/** The search page path of a location search string ('?q=…'), for PageState.back. */
export function searchPath(search: string): string {
  return `/${search}`
}

/** A back target from router state: only a local search path ('/?…'), else null. */
export function safeBack(v: unknown): string | null {
  return typeof v === 'string' && v.startsWith('/?') ? v : null
}

/** The search URL that the slot is kept for: without the map view, in a fixed order. */
function slotKey(search: string): string {
  const p = new URLSearchParams(search)
  for (const k of MAP_VIEW) p.delete(k)
  p.sort()
  return p.toString()
}

type Click = { button: number; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean }

/**
 * Keeps the scroll position of the results for the return. A click that opens a new tab or
 * window (a modifier key, a middle click) does not leave this page: nothing is kept.
 */
export function rememberReturn(e?: Click): void {
  if (e && (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) return
  try {
    sessionStorage.setItem(
      KEY,
      JSON.stringify({ s: slotKey(window.location.search), y: Math.round(window.scrollY) }),
    )
    // the browser's own restore runs before the list has its height, and moves the page to the top
    window.history.scrollRestoration = 'manual'
  } catch {
    // no storage: no restore
  }
}

/**
 * The kept scroll position if it is for this search (the URL now), else null. A pure read, for
 * the first render of the results: the list virtualizer starts at this offset (Results.tsx).
 */
export function pendingReturn(): number | null {
  try {
    const raw = sessionStorage.getItem(KEY)
    if (raw == null) return null
    const slot = JSON.parse(raw) as { s?: unknown; y?: unknown } | null
    if (slot?.s === slotKey(window.location.search) && typeof slot.y === 'number' && slot.y > 0) return slot.y
  } catch {
    // no storage, or a bad value: no restore
  }
  return null
}

/** After the first render of the results: the kept position is used once (or not at all). */
export function clearReturn(): void {
  try {
    sessionStorage.removeItem(KEY)
  } catch {
    // no storage
  }
}
