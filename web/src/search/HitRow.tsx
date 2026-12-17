import type { CSSProperties, Ref } from 'react'
import { Link, useLocation } from 'react-router'
import { pageUrl } from '../api/client'
import { RetryImage } from '../app/RetryImage'
import type { Hit } from '../api/types'
import { SaveToggle } from '../saved/SaveToggle'
import { hitName } from './labels'
import { hitInfo, hitLink, hitState } from './links'
import { rememberReturn, searchPath } from './returnTo'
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
  ref?: Ref<HTMLLIElement>
  style?: CSSProperties
  dataIndex?: number
  setSize?: number
}) {
  const { hit } = props
  const name = hitName(hit)
  const to = hitLink(hit, props.requestId, props.query)
  const state = hitState(hit, searchPath(useLocation().search))
  return (
    <li
      ref={props.ref}
      style={props.style}
      data-index={props.dataIndex}
      aria-setsize={props.setSize}
      aria-posinset={hit.rank}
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
      <div className={styles.thumbLink}>
        {hit.page_image && (
          <RetryImage
            className={styles.thumb}
            src={pageUrl(hit.page_image.doc_id, hit.page_image.page, 256)}
            alt=""
            width={96}
            wrap={(img) => (
              <Link to={to} state={state} onClick={rememberReturn} tabIndex={-1} aria-hidden>
                {img}
              </Link>
            )}
          />
        )}
      </div>
      <div className={styles.body}>
        <Link to={to} state={state} onClick={rememberReturn} className={styles.name}>
          {name}
        </Link>
        <div className={styles.meta}>
          {hit.title && hit.accession ? `${hit.accession} · ` : ''}
          {pages(hit)}
          {hit.confidence === 'low' ? ' · weak match' : ''}{' '}
          <SaveToggle info={hitInfo(hit, props.query)} small />
        </div>
        <p className={styles.text}>{hit.text ?? 'No text for this page.'}</p>
      </div>
    </li>
  )
}
