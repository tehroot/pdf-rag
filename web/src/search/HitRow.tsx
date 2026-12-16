import { Link } from 'react-router'
import { pageUrl } from '../api/client'
import type { Hit } from '../api/types'
import styles from './SearchPage.module.css'

function pages(hit: Hit): string {
  return hit.page_start === hit.page_end
    ? `page ${hit.page}`
    : `page ${hit.page} (text on ${hit.page_start}–${hit.page_end})`
}

export function HitRow({ hit, requestId, query }: { hit: Hit; requestId: string; query: string }) {
  const name = hit.title ?? hit.accession ?? 'Untitled document'
  const to = `/page/${hit.doc_id}/${hit.page}?${new URLSearchParams({ rid: requestId, q: query })}`
  return (
    <li className={styles.hit}>
      <Link to={to} className={styles.thumbLink} tabIndex={-1} aria-hidden={hit.page_image == null}>
        {hit.page_image && (
          <img
            className={styles.thumb}
            src={pageUrl(hit.page_image.doc_id, hit.page_image.page, 256)}
            alt=""
            loading="lazy"
            width={128}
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
