import { Link } from 'react-router'
import { TermsFull } from './TermsText'
import styles from './Terms.module.css'

/** /terms: the full text of the search terms. */
export function TermsPage() {
  return (
    <article className={styles.page}>
      <h1>Terms of use: search logging</h1>
      <TermsFull />
      <p>
        <Link to="/">Back to search</Link>
      </p>
    </article>
  )
}
