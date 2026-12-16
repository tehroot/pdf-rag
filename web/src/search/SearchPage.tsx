import { lazy, Suspense, useState } from 'react'
import { useSearch } from '../api/queries'
import { failureText } from './messages'
import { HitRow } from './HitRow'
import { hitLink } from './links'
import { SearchBox } from './SearchBox'
import { useSearchUrl } from './useSearchUrl'
import styles from './SearchPage.module.css'

// deck.gl is most of the bundle: the list must not wait for it.
const MapPane = lazy(() => import('../map/MapPane').then((m) => ({ default: m.MapPane })))

export function SearchPage() {
  const { query, mode, submit } = useSearchUrl()
  const result = useSearch(query, mode)
  // The hit under the pointer, in the list or on the map (L4: list and map linked).
  const [activeRank, setActiveRank] = useState<number | null>(null)
  const data = result.data

  return (
    <div className={styles.page}>
      <div className={styles.listColumn}>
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
                <ol className={styles.list}>
                  {data.hits.map((h) => (
                    <HitRow
                      key={`${h.doc_id}:${h.page}:${h.rank}`}
                      hit={h}
                      requestId={data.request_id}
                      query={query}
                      active={h.rank === activeRank}
                      onActive={setActiveRank}
                    />
                  ))}
                </ol>
              )}
            </>
          )}
        </section>
      </div>
      <aside className={styles.mapColumn} aria-label="Map of the archive">
        <Suspense fallback={null}>
          <MapPane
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
