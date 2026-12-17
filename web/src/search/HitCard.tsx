import { Link, useLocation } from 'react-router'
import { pageUrl } from '../api/client'
import { RetryImage } from '../app/RetryImage'
import type { Hit } from '../api/types'
import { SaveToggle } from '../saved/SaveToggle'
import { hitName, matchLabel } from './labels'
import { hitInfo, hitLink, hitState } from './links'
import { rememberReturn, searchPath } from './returnTo'
import styles from './Results.module.css'

/** One grid card: page thumbnail, name, page number, match label. */
export function HitCard(props: {
  hit: Hit
  requestId: string
  query: string
  active: boolean
  onActive: (rank: number | null) => void
  setSize: number
}) {
  const { hit } = props
  const label = matchLabel(hit.confidence)
  const to = hitLink(hit, props.requestId, props.query)
  const state = hitState(hit, searchPath(useLocation().search))
  return (
    <div
      role="listitem"
      aria-setsize={props.setSize}
      aria-posinset={hit.rank}
      className={props.active ? `${styles.card} ${styles.active}` : styles.card}
      onMouseEnter={() => props.onActive(hit.rank)}
      onMouseLeave={() => props.onActive(null)}
      onFocus={() => props.onActive(hit.rank)}
      onBlur={() => props.onActive(null)}
      data-rank={hit.rank}
    >
      {/* the thumbnail has its own link: a failed image shows a Retry button, which must not sit in a link */}
      <div className={styles.cardThumb}>
        {hit.page_image ? (
          <RetryImage
            src={pageUrl(hit.page_image.doc_id, hit.page_image.page, 256)}
            alt=""
            width={256}
            wrap={(img) => (
              <Link
                to={to}
                state={state}
                onClick={rememberReturn}
                tabIndex={-1}
                aria-hidden
                className={styles.cardThumbLink}
              >
                {img}
              </Link>
            )}
          />
        ) : null}
        <span className={styles.cardRank} aria-hidden>
          {hit.rank}
        </span>
      </div>
      <Link to={to} state={state} onClick={rememberReturn} className={styles.cardLink}>
        <span className={styles.cardName}>{hitName(hit)}</span>
      </Link>
      <span className={styles.cardMeta}>
        page {hit.page}
        {label ? ` · ${label}` : ''} <SaveToggle info={hitInfo(hit, props.query)} small />
      </span>
    </div>
  )
}
