import { useEffect, useMemo, useState } from 'react'
import { Link, useLocation, useParams, useSearchParams } from 'react-router'
import { ApiFailure, pageUrl } from '../api/client'
import { useOverlay } from '../api/queries'
import { RetryImage } from '../app/RetryImage'
import { SaveToggle } from '../saved/SaveToggle'
import { recordView, type PageInfo } from '../saved/store'
import { readPageState } from '../search/links'
import { failureText } from '../search/messages'
import { decodeValues } from './decode'
import { OverlayCanvas } from './OverlayCanvas'
import styles from './PageView.module.css'

function overlayError(error: unknown): string {
  if (error instanceof ApiFailure && error.code === 'query_expired')
    return 'The highlight for this search has expired. Search again to see it.'
  if (error instanceof ApiFailure && error.code === 'not_found') return 'There is no highlight for this page.'
  return failureText(error, 'page')
}

export function PageView() {
  const { docId = '', page: pageParam = '' } = useParams()
  const [params] = useSearchParams()
  const page = Number.parseInt(pageParam, 10)
  const rid = params.get('rid')
  const query = params.get('q')
  const [opacity, setOpacity] = useState(0.85)
  const overlay = useOverlay(rid, docId, page)
  const location = useLocation()
  const known = readPageState(location.state)
  const valid = Number.isInteger(page) && page >= 1
  const info: PageInfo = { doc_id: docId, page, accession: known.accession, title: known.title, query }

  // the recently viewed list (saved-list-v1 §2.2): one entry per page, newest first
  useEffect(() => {
    if (valid && docId)
      recordView({ doc_id: docId, page, accession: known.accession, title: known.title, query })
  }, [valid, docId, page, known.accession, known.title, query])

  const values = useMemo(
    () => (overlay.data ? decodeValues(overlay.data.values, overlay.data.h, overlay.data.w) : null),
    [overlay.data],
  )

  if (!valid) return <p>Page not found.</p>
  // the full search URL from the result link (depth, mode, view, map); a pasted link has the query only
  const back = known.back ?? (query ? `/?${new URLSearchParams({ q: query })}` : null)

  return (
    <article className={styles.view}>
      <nav className={styles.nav} aria-label="Page">
        {back && <Link to={back}>Back to results</Link>}
        {page > 1 && (
          <Link to={`/page/${docId}/${page - 1}`} state={location.state}>
            Previous page
          </Link>
        )}
        <Link to={`/page/${docId}/${page + 1}`} state={location.state}>
          Next page
        </Link>
        <span className={styles.where}>Page {page}</span>
        <SaveToggle info={info} label="Save page" small />
      </nav>

      {rid && (
        <div className={styles.controls}>
          {overlay.isPending && <span className={styles.muted}>Loading the highlight…</span>}
          {overlay.isError && <span className={styles.muted}>{overlayError(overlay.error)}</span>}
          {values && (
            <>
              <label className={styles.slider}>
                Highlight
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={Math.round(opacity * 100)}
                  onChange={(e) => setOpacity(Number(e.target.value) / 100)}
                />
              </label>
              <span className={styles.muted}>Dark red: strong match. Orange: weak match.</span>
            </>
          )}
        </div>
      )}

      <div className={styles.sheet}>
        <RetryImage
          className={styles.image}
          src={pageUrl(docId, page, 1024)}
          alt={`Page ${page}`}
          priority={1}
        />
        {values && overlay.data && (
          <OverlayCanvas values={values} h={overlay.data.h} w={overlay.data.w} opacity={opacity} />
        )}
      </div>
    </article>
  )
}
