import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { useHealth } from '../api/queries'
import { useAuth } from '../auth/context'
import { type NoticeLevel, useSiteNotice } from './statusApi'
import styles from './SystemStatusBanner.module.css'

const DISMISS_STORAGE_KEY = 'pdfrag.status.dismissed'

interface ActiveAlert {
  key: string
  level: NoticeLevel
  label: string
  title: string
  message: string
  eta?: string | null
  updatedAt?: string | null
  showPopup: boolean
}

function readDismissed(): string | null {
  try {
    return sessionStorage.getItem(DISMISS_STORAGE_KEY)
  } catch {
    return null
  }
}

function writeDismissed(key: string): void {
  try {
    sessionStorage.setItem(DISMISS_STORAGE_KEY, key)
  } catch {
    // storage blocked
  }
}

function formatUpdated(iso: string | null | undefined): string | null {
  if (!iso) return null
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return null
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

/**
 * Site-wide system status banner + one-time-per-session dismissible alert popup.
 * Combines operator notices (/pages/_status/notice.json) with automatic outage detection
 * from GET /api/health. Clears automatically once the alert resolves.
 */
export function SystemStatusBanner() {
  const auth = useAuth()
  const health = useHealth(auth.status === 'signedIn').data
  const notice = useSiteNotice().data
  const [dismissedKey, setDismissedKey] = useState<string | null>(() => readDismissed())

  let alert: ActiveAlert | null = null
  if (notice?.active) {
    alert = {
      key: `notice|${notice.level}|${notice.title}|${notice.updated_at ?? ''}`,
      level: notice.level,
      label: notice.level === 'error' ? 'Outage' : notice.level === 'warning' ? 'Maintenance' : 'Notice',
      title: notice.title,
      message: notice.message,
      eta: notice.eta,
      updatedAt: notice.updated_at,
      showPopup: notice.level === 'warning' || notice.level === 'error',
    }
  } else if (health?.status === 'offline') {
    alert = {
      key: 'auto|offline',
      level: 'warning',
      label: 'Search Offline',
      title: 'Search is temporarily unavailable',
      message:
        'The search backend is currently offline or recovering. Corpus map exploration and saved pages still work.',
      showPopup: true,
    }
  }

  const popupOpen = Boolean(alert && alert.showPopup && dismissedKey !== alert.key)

  useEffect(() => {
    if (!popupOpen || !alert) return
    const currentKey = alert.key
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        writeDismissed(currentKey)
        setDismissedKey(currentKey)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [popupOpen, alert])

  if (!alert) return null

  const dismiss = () => {
    writeDismissed(alert.key)
    setDismissedKey(alert.key)
  }

  const levelClass =
    alert.level === 'error' ? styles.error : alert.level === 'warning' ? styles.warning : styles.info
  const dialogLevelClass =
    alert.level === 'error'
      ? styles.dialogError
      : alert.level === 'warning'
        ? styles.dialogWarning
        : styles.dialogInfo
  const updated = formatUpdated(alert.updatedAt)

  return (
    <>
      <div className={`${styles.banner} ${levelClass}`} role="status" data-testid="system-status-banner">
        <span className={styles.badge}>{alert.label}</span>
        <span className={styles.text}>
          <span className={styles.title}>{alert.title}:</span>
          {alert.message}
          {alert.eta && <span className={styles.meta}>ETA: {alert.eta}</span>}
          {updated && <span className={styles.meta}>Updated {updated}</span>}
        </span>
        <Link to="/status" className={styles.link}>
          Cluster status
        </Link>
      </div>
      {popupOpen && (
        <div className={styles.backdrop} role="presentation" onClick={dismiss}>
          <div
            className={`${styles.dialog} ${dialogLevelClass}`}
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="status-dialog-title"
            data-testid="system-status-popup"
            onClick={(e) => e.stopPropagation()}
          >
            <span className={`${styles.badge} ${levelClass}`}>{alert.label}</span>
            <h2 id="status-dialog-title" className={styles.dialogHeading}>
              {alert.title}
            </h2>
            <p className={styles.dialogBody}>{alert.message}</p>
            {(alert.eta || updated) && (
              <p className={styles.dialogMeta}>
                {alert.eta ? `Estimated recovery: ${alert.eta}` : ''}
                {alert.eta && updated ? ' · ' : ''}
                {updated ? `Last updated ${updated}` : ''}
              </p>
            )}
            <div className={styles.dialogActions}>
              <Link to="/status" className={styles.secondaryLink} onClick={dismiss}>
                View cluster status &amp; stats
              </Link>
              <button type="button" className={styles.primaryBtn} onClick={dismiss}>
                Dismiss &amp; continue
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
