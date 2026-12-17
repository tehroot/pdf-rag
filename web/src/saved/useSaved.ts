import { useSyncExternalStore } from 'react'
import { getState, isMemoryOnly, subscribe, type SavedState } from './store'

/** The saved list and the recent pages; re-renders on each change, also from other tabs. */
export function useSavedState(): SavedState {
  return useSyncExternalStore(subscribe, getState, getState)
}

/** True when the browser refused a write: the list lives in this tab only. */
export function useMemoryOnly(): boolean {
  return useSyncExternalStore(subscribe, isMemoryOnly, isMemoryOnly)
}
