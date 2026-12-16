import { useCallback, useState } from 'react'

/**
 * The share of the width that the result list takes; the map takes the rest. A layout
 * preference of this browser (localStorage), not view state of a result, so not in the URL.
 */
export const RATIO_MIN = 0.2
export const RATIO_MAX = 0.8
export const RATIO_DEFAULT = 0.5
export const RATIO_STEP = 0.05
const KEY = 'pdf-rag.listRatio'

export function clampRatio(r: number): number {
  return Number.isFinite(r) ? Math.min(RATIO_MAX, Math.max(RATIO_MIN, r)) : RATIO_DEFAULT
}

/** The ratio for a pointer x inside the page box. */
export function ratioFromPointer(clientX: number, left: number, width: number): number {
  return clampRatio(width > 0 ? (clientX - left) / width : RATIO_DEFAULT)
}

/** Arrow keys move the handle by one step; Home / End go to the ends; other keys: null. */
export function ratioFromKey(ratio: number, key: string): number | null {
  switch (key) {
    case 'ArrowLeft':
      return clampRatio(ratio - RATIO_STEP)
    case 'ArrowRight':
      return clampRatio(ratio + RATIO_STEP)
    case 'Home':
      return RATIO_MIN
    case 'End':
      return RATIO_MAX
    default:
      return null
  }
}

function load(): number {
  try {
    const v = window.localStorage.getItem(KEY)
    return v == null ? RATIO_DEFAULT : clampRatio(Number.parseFloat(v))
  } catch {
    return RATIO_DEFAULT
  }
}

export function useListRatio(): [number, (r: number) => void] {
  const [ratio, setRatio] = useState(load)
  const set = useCallback((r: number) => {
    const c = clampRatio(r)
    setRatio(c)
    try {
      window.localStorage.setItem(KEY, String(c))
    } catch {
      // storage off (private mode): the ratio still works for this page
    }
  }, [])
  return [ratio, set]
}
