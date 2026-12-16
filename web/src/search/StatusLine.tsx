import { useHealth } from '../api/queries'
import type { Tier } from '../api/types'
import { useAuth } from '../auth/context'
import { localTime } from './messages'
import styles from './SearchPage.module.css'

const TIER: Record<Tier, string> = { anonymous: 'Not signed in', member: 'Member', owner: 'Owner' }

/**
 * One line from GET /api/health: the tier, the searches used today, the reset time; page views
 * only when more than 80 % are used; "offline" when the home search worker is gone. Nothing
 * when the route does not answer (the dev server, an old broker).
 */
export function StatusLine() {
  const auth = useAuth()
  const h = useHealth(auth.status === 'signedIn').data
  // an answer of another shape (a proxy page, an old broker) shows nothing
  if (!h || !h.limits || !h.used || (h.status !== 'online' && h.status !== 'offline')) return null
  if (h.status === 'offline')
    return (
      <p className={styles.statusLine} data-testid="status-line">
        Search is offline right now. The map still works.
      </p>
    )
  const pages =
    h.limits.pages > 0 && h.used.pages > 0.8 * h.limits.pages
      ? ` · ${h.used.pages} of ${h.limits.pages} page views`
      : ''
  return (
    <p className={styles.statusLine} data-testid="status-line">
      {TIER[h.tier]} · {h.used.searches} of {h.limits.searches} searches today{pages} · resets at{' '}
      {localTime(h.reset_at)}
    </p>
  )
}
