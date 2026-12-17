import { useQueryClient } from '@tanstack/react-query'
import { lazy, Suspense, useEffect, useRef, useState, type CSSProperties } from 'react'
import { Link, useSearchParams } from 'react-router'
import { ApiFailure } from '../api/client'
import { searchStatusKey, useSearch } from '../api/queries'
import { useJobStatus } from '../api/jobs'
import { hasSelection, parseSelection, withSelection } from '../map/selection'
import { busy, failureText } from './messages'
import { Results } from './Results'
import { hitLink } from './links'
import { SearchBox } from './SearchBox'
import { StatusLine } from './StatusLine'
import { useListRatio } from './split'
import { Splitter } from './Splitter'
import { ViewToggle } from './ViewToggle'
import { useSearchUrl } from './useSearchUrl'
import { clearTerms } from '../terms/terms'
import { TermsGate } from '../terms/TermsGate'
import { useTermsGate } from '../terms/useTermsGate'
import styles from './SearchPage.module.css'

// deck.gl is most of the bundle: the list must not wait for it.
const MapPane = lazy(() => import('../map/MapPane').then((m) => ({ default: m.MapPane })))

export function SearchPage() {
  const { query, mode, depth, view, mapFull, submit, setView, setMapFull } = useSearchUrl()
  const [ratio, setRatio] = useListRatio()
  const box = useRef<HTMLDivElement>(null)

  const [params, setParams] = useSearchParams()
  const selection = parseSelection(params)
  const selectedRank = selection?.kind === 'hit' ? selection.rank : null

  // Escape clears the map selection first, then leaves the full map. The handler reads the URL
  // at the key press, not from the last render: a second Escape right after the first must see
  // the cleared selection even before React has rendered it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      const now = new URLSearchParams(window.location.search)
      if (hasSelection(now)) {
        setParams(withSelection(now, null), { replace: true })
      } else if (now.get('map') === 'full') {
        now.delete('map')
        setParams(now)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setParams])
  // The search terms (plan search-terms-v1 §4): no search until they are accepted.
  const terms = useTermsGate()
  const allowed = terms.state === 'accepted'
  const result = useSearch(query, mode, depth, allowed)
  const jobStatus = useJobStatus(searchStatusKey(query, mode, depth))
  // the counters of the status line change with each search that ends
  const client = useQueryClient()
  // Only a search that ends while this page is open: a return to cached results sends no call.
  const settled = result.dataUpdatedAt + result.errorUpdatedAt
  const settledAtMount = useRef(settled)
  useEffect(() => {
    if (settled > 0 && settled !== settledAtMount.current)
      void client.invalidateQueries({ queryKey: ['health'] })
  }, [settled, client])
  // 403 terms_required (a new version, a cleared store, an old account acceptance): ask again.
  // After Accept, the search runs again (enabled goes from false to true).
  const refused = result.error instanceof ApiFailure && result.error.code === 'terms_required'
  useEffect(() => {
    if (refused) {
      clearTerms()
      void client.invalidateQueries({ queryKey: ['health'] })
    }
  }, [refused, client])
  // The hit under the pointer, in the list or on the map (L4: list and map linked).
  const [activeRank, setActiveRank] = useState<number | null>(null)
  const data = allowed ? result.data : undefined

  return (
    <div
      ref={box}
      className={mapFull ? `${styles.page} ${styles.full}` : styles.page}
      style={{ '--list': `${ratio}fr`, '--map': `${1 - ratio}fr` } as CSSProperties}
    >
      <div className={styles.listColumn} hidden={mapFull}>
        {allowed && (
          <>
            <SearchBox
              key={`${query}|${mode}|${depth}`}
              query={query}
              mode={mode}
              depth={depth}
              onSubmit={submit}
            />
            <p className={styles.notice}>
              All searches are logged and kept with no fixed deletion date.{' '}
              <Link to="/terms">Terms of use</Link>
            </p>
          </>
        )}
        {terms.state === 'gate' && <TermsGate onAccept={terms.accept} />}
        <StatusLine />
        <section aria-live="polite" className={styles.results}>
          {allowed && query && result.isPending && (
            <p className={styles.status}>{jobStatus === 'queued' ? 'Waiting in the queue…' : 'Searching…'}</p>
          )}
          {allowed && result.isError && (
            // a busy service is a state, not a fault: the status style, not the error style
            <p className={busy(result.error) ? styles.status : styles.error}>{failureText(result.error)}</p>
          )}
          {data && (
            <>
              {data.warnings.includes('visual_unavailable') && (
                <p className={styles.status}>
                  Page image matching is not available now. These results use the text only.
                </p>
              )}
              {data.hits.length === 0 ? (
                <p className={styles.status}>No results.</p>
              ) : (
                <>
                  {data.mode === 'fusion' &&
                    data.visual_depth > 0 &&
                    data.visual_depth < data.hits.length && (
                      <p className={styles.status} data-testid="visual-depth">
                        The image match covers only the top {data.visual_depth} pages. The text match ranks
                        the other results.
                      </p>
                    )}
                  <ViewToggle view={view} onChange={setView} />
                  <Results
                    hits={data.hits}
                    view={view}
                    requestId={data.request_id}
                    query={query}
                    activeRank={activeRank ?? selectedRank}
                    onActive={setActiveRank}
                  />
                </>
              )}
            </>
          )}
        </section>
      </div>
      {!mapFull && <Splitter ratio={ratio} onRatio={setRatio} box={box} controls="map-column" />}
      <aside id="map-column" className={styles.mapColumn} aria-label="Map of the archive">
        <Suspense fallback={null}>
          <MapPane
            full={mapFull}
            onFull={setMapFull}
            response={data}
            activeRank={activeRank}
            onActiveRank={setActiveRank}
            hitLink={(rank) => {
              const h = data?.hits.find((x) => x.rank === rank)
              return h && data ? hitLink(h, data.request_id, query) : null
            }}
          />
        </Suspense>
      </aside>
    </div>
  )
}
