import { lazy, Suspense, useEffect, useRef, useState, type CSSProperties } from 'react'
import { useSearch } from '../api/queries'
import { failureText } from './messages'
import { Results } from './Results'
import { hitLink } from './links'
import { SearchBox } from './SearchBox'
import { useListRatio } from './split'
import { Splitter } from './Splitter'
import { ViewToggle } from './ViewToggle'
import { useSearchUrl } from './useSearchUrl'
import styles from './SearchPage.module.css'

// deck.gl is most of the bundle: the list must not wait for it.
const MapPane = lazy(() => import('../map/MapPane').then((m) => ({ default: m.MapPane })))

export function SearchPage() {
  const { query, mode, view, mapFull, submit, setView, setMapFull } = useSearchUrl()
  const [ratio, setRatio] = useListRatio()
  const box = useRef<HTMLDivElement>(null)

  // Escape leaves the full map
  useEffect(() => {
    if (!mapFull) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setMapFull(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [mapFull, setMapFull])
  const result = useSearch(query, mode)
  // The hit under the pointer, in the list or on the map (L4: list and map linked).
  const [activeRank, setActiveRank] = useState<number | null>(null)
  const data = result.data

  return (
    <div
      ref={box}
      className={mapFull ? `${styles.page} ${styles.full}` : styles.page}
      style={{ '--list': `${ratio}fr`, '--map': `${1 - ratio}fr` } as CSSProperties}
    >
      <div className={styles.listColumn} hidden={mapFull}>
        <SearchBox key={`${query}|${mode}`} query={query} mode={mode} onSubmit={submit} />
        <section aria-live="polite" className={styles.results}>
          {query && result.isPending && <p className={styles.status}>Searching…</p>}
          {result.isError && <p className={styles.error}>{failureText(result.error)}</p>}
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
                  <ViewToggle view={view} onChange={setView} />
                  <Results
                    hits={data.hits}
                    view={view}
                    requestId={data.request_id}
                    query={query}
                    activeRank={activeRank}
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
