import { Link } from 'react-router'
import { pageUrl } from '../api/client'
import type { Hit } from '../api/types'
import { hitLink } from './links'
import styles from './SearchPage.module.css'

function pages(hit: Hit): string {
  return hit.page_start === hit.page_end
    ? `page ${hit.page}`
    : `page ${hit.page} (text on ${hit.page_start}–${hit.page_end})`
}

export function HitRow(props: {
  hit: Hit
  requestId: string
  query: string
  active: boolean
  onActive: (rank: number | null) => void
}) {
  const { hit } = props
  const name = hit.title ?? hit.accession ?? 'Untitled document'
  const to = hitLink(hit, props.requestId, props.query)
  return (
    <li
      className={props.active ? `${styles.hit} ${styles.active}` : styles.hit}
      onMouseEnter={() => props.onActive(hit.rank)}
      onMouseLeave={() => props.onActive(null)}
      onFocus={() => props.onActive(hit.rank)}
      onBlur={() => props.onActive(null)}
      data-rank={hit.rank}
    >
      <span className={styles.rank} aria-hidden>
        {hit.rank}
      </span>
      <Link to={to} className={styles.thumbLink} tabIndex={-1} aria-hidden={hit.page_image == null}>
        {hit.page_image && (
          <img
            className={styles.thumb}
            src={pageUrl(hit.page_image.doc_id, hit.page_image.page, 256)}
            alt=""
            loading="lazy"
            width={96}
          />
        )}
      </Link>
      <div className={styles.body}>
        <Link to={to} className={styles.name}>
          {name}
        </Link>
        <div className={styles.meta}>
          {hit.title && hit.accession ? `${hit.accession} · ` : ''}
          {pages(hit)}
          {hit.confidence === 'low' ? ' · weak match' : ''}
        </div>
        <p className={styles.text}>{hit.text ?? 'No text for this page.'}</p>
      </div>
    </li>
  )
}
