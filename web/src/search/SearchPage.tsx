import { useSearch } from '../api/queries'
import { failureText } from './messages'
import { HitRow } from './HitRow'
import { SearchBox } from './SearchBox'
import { useSearchUrl } from './useSearchUrl'
import styles from './SearchPage.module.css'

export function SearchPage() {
  const { query, mode, submit } = useSearchUrl()
  const result = useSearch(query, mode)

  return (
    <>
      <SearchBox key={`${query}|${mode}`} query={query} mode={mode} onSubmit={submit} />
      <section aria-live="polite" className={styles.results}>
        {query && result.isPending && <p className={styles.status}>Searching…</p>}
        {result.isError && <p className={styles.error}>{failureText(result.error)}</p>}
        {result.data && (
          <>
            {result.data.warnings.includes('visual_unavailable') && (
              <p className={styles.status}>
                Page image matching is not available now. These results use the text only.
              </p>
            )}
            {result.data.hits.length === 0 ? (
              <p className={styles.status}>No results.</p>
            ) : (
              <ol className={styles.list}>
                {result.data.hits.map((h) => (
                  <HitRow
                    key={`${h.doc_id}:${h.page}:${h.rank}`}
                    hit={h}
                    requestId={result.data.request_id}
                    query={query}
                  />
                ))}
              </ol>
            )}
          </>
        )}
      </section>
    </>
  )
}
