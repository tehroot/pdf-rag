import { useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { ApiFailure, pageUrl } from '../api/client'
import { useOverlay } from '../api/queries'
import { RetryImage } from '../app/RetryImage'
import { failureText } from '../search/messages'
import { decodeValues } from './decode'
import { OverlayCanvas } from './OverlayCanvas'
import styles from './PageView.module.css'

function overlayError(error: unknown): string {
  if (error instanceof ApiFailure && error.code === 'query_expired')
    return 'The highlight for this search has expired. Search again to see it.'
  if (error instanceof ApiFailure && error.code === 'not_found') return 'There is no highlight for this page.'
  return failureText(error)
}

export function PageView() {
  const { docId = '', page: pageParam = '' } = useParams()
  const [params] = useSearchParams()
  const page = Number.parseInt(pageParam, 10)
  const rid = params.get('rid')
  const query = params.get('q')
  const [opacity, setOpacity] = useState(0.85)
  const [imageFailed, setImageFailed] = useState(false)
  const overlay = useOverlay(rid, docId, page)

  const values = useMemo(
    () => (overlay.data ? decodeValues(overlay.data.values, overlay.data.h, overlay.data.w) : null),
    [overlay.data],
  )

  if (!Number.isInteger(page) || page < 1) return <p>Page not found.</p>
  const back = query ? `/?${new URLSearchParams({ q: query })}` : null

  return (
    <article className={styles.view}>
      <nav className={styles.nav} aria-label="Page">
        {back && <Link to={back}>Back to results</Link>}
        {page > 1 && <Link to={`/page/${docId}/${page - 1}`}>Previous page</Link>}
        <Link to={`/page/${docId}/${page + 1}`}>Next page</Link>
        <span className={styles.where}>Page {page}</span>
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

      {imageFailed ? (
        <p>This page has no image.</p>
      ) : (
        <div className={styles.sheet}>
          <RetryImage
            className={styles.image}
            src={pageUrl(docId, page, 1024)}
            alt={`Page ${page}`}
            onGiveUp={() => setImageFailed(true)}
          />
          {values && overlay.data && (
            <OverlayCanvas values={values} h={overlay.data.h} w={overlay.data.w} opacity={opacity} />
          )}
        </div>
      )}
    </article>
  )
}
