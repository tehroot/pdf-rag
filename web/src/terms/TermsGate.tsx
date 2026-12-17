import { Link } from 'react-router'
import { TermsSummary } from './TermsText'
import styles from './Terms.module.css'

/**
 * In place of the search form until the person accepts (plan search-terms-v1 §4). No search is
 * sent before Accept; the map works without it. After Accept the search form mounts and its
 * input takes the focus (autoFocus).
 */
export function TermsGate({ onAccept }: { onAccept: () => void }) {
  return (
    <section className={styles.gate} aria-labelledby="terms-heading" data-testid="terms-gate">
      <h2 id="terms-heading" className={styles.heading}>
        Search terms
      </h2>
      <TermsSummary />
      <div className={styles.actions}>
        <button type="button" className={styles.accept} onClick={onAccept}>
          Accept
        </button>
        <Link to="/terms">Read the full terms</Link>
      </div>
    </section>
  )
}
