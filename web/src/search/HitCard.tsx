import { Link } from 'react-router'
import { pageUrl } from '../api/client'
import { RetryImage } from '../app/RetryImage'
import type { Hit } from '../api/types'
import { hitName, matchLabel } from './labels'
import { hitLink } from './links'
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
      <Link to={hitLink(hit, props.requestId, props.query)} className={styles.cardLink}>
        <span className={styles.cardThumb}>
          {hit.page_image ? (
            <RetryImage
              src={pageUrl(hit.page_image.doc_id, hit.page_image.page, 256)}
              alt=""
              loading="lazy"
              width={256}
            />
          ) : null}
          <span className={styles.cardRank} aria-hidden>
            {hit.rank}
          </span>
        </span>
        <span className={styles.cardName}>{hitName(hit)}</span>
      </Link>
      <span className={styles.cardMeta}>
        page {hit.page}
        {label ? ` · ${label}` : ''}
      </span>
    </div>
  )
}
