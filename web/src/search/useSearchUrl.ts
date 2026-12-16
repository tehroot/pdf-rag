import { useCallback } from 'react'
import { useSearchParams } from 'react-router'
import type { SearchMode } from '../api/types'

/** Search state in the URL (U1), so a result list can be shared and reloaded. */
export function useSearchUrl() {
  const [params, setParams] = useSearchParams()
  const query = (params.get('q') ?? '').trim()
  const mode: SearchMode = params.get('mode') === 'text_only' ? 'text_only' : 'auto'

  const submit = useCallback(
    (q: string, m: SearchMode) => {
      const next = new URLSearchParams()
      if (q.trim()) next.set('q', q.trim())
      if (m === 'text_only') next.set('mode', m)
      setParams(next)
    },
    [setParams],
  )

  return { query, mode, submit }
}
