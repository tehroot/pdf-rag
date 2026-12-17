/**
 * The search terms (plan docs/plans/search-terms-v1.md). A person accepts the current version
 * before the first search; the browser keeps the accepted version, and each search sends it in
 * the body field `terms`. A new version (a new TERMS_VERSION, and the same id in the API's
 * TERMS_VERSIONS) asks again. The text is in TermsText.tsx.
 */
export const TERMS_VERSION = 'terms-v1'

const KEY = 'pdf-rag.terms'
// A browser that refuses localStorage keeps the acceptance for this tab only.
let memory: string | null = null
const listeners = new Set<() => void>()

function notify() {
  for (const l of listeners) l()
}

export function storedTerms(): string | null {
  try {
    return localStorage.getItem(KEY) ?? memory
  } catch {
    return memory
  }
}

/** True when this browser accepted the current version. */
export function acceptedHere(): boolean {
  return storedTerms() === TERMS_VERSION
}

export function storeTerms(): void {
  memory = TERMS_VERSION
  try {
    localStorage.setItem(KEY, TERMS_VERSION)
  } catch {
    // memory only
  }
  notify()
}

export function clearTerms(): void {
  memory = null
  try {
    localStorage.removeItem(KEY)
  } catch {
    // memory only
  }
  notify()
}

/** The search body field: the current version, when this browser accepted it. */
export function termsField(): { terms?: string } {
  return acceptedHere() ? { terms: TERMS_VERSION } : {}
}

/** For useSyncExternalStore: changes in this tab, and in other tabs (the storage event). */
export function subscribeTerms(listener: () => void): () => void {
  listeners.add(listener)
  const onStorage = (e: StorageEvent) => {
    if (e.key === KEY || e.key === null) listener()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}
