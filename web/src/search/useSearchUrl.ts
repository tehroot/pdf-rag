import { useCallback } from 'react'
import { useSearchParams } from 'react-router'
import type { SearchMode } from '../api/types'
import { DEPTH_DEFAULT, parseDepth } from './depth'

export type ResultView = 'list' | 'grid'

/** Search state in the URL (U1), so a result list can be shared and reloaded. */
export function useSearchUrl() {
  const [params, setParams] = useSearchParams()
  const query = (params.get('q') ?? '').trim()
  const mode: SearchMode = params.get('mode') === 'text_only' ? 'text_only' : 'auto'
  // the result depth (top_k); 5 is the default and has no parameter
  const depth = parseDepth(params.get('k'))
  // list is the default and has no parameter
  const view: ResultView = params.get('view') === 'grid' ? 'grid' : 'list'
  // the map over the full width (results hidden); shareable, so in the URL
  const mapFull = params.get('map') === 'full'

  const submit = useCallback(
    (q: string, m: SearchMode, k: number) => {
      const next = new URLSearchParams()
      if (q.trim()) next.set('q', q.trim())
      if (m === 'text_only') next.set('mode', m)
      if (k !== DEPTH_DEFAULT) next.set('k', String(k))
      if (params.get('view') === 'grid') next.set('view', 'grid')
      // a new search shows its results, also from the full map
      setParams(next)
    },
    [params, setParams],
  )

  const setView = useCallback(
    (v: ResultView) => {
      const next = new URLSearchParams(params)
      if (v === 'grid') next.set('view', 'grid')
      else next.delete('view')
      setParams(next, { replace: true })
    },
    [params, setParams],
  )

  const setMapFull = useCallback(
    (full: boolean) => {
      const next = new URLSearchParams(params)
      if (full) next.set('map', 'full')
      else next.delete('map')
      setParams(next)
    },
    [params, setParams],
  )

  return { query, mode, depth, view, mapFull, submit, setView, setMapFull }
}
