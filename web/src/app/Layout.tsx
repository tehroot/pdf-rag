import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { useHealth } from '../api/queries'
import { AccountMenu } from '../auth/AccountMenu'
import { useAuth } from '../auth/context'
import { liveItems } from '../saved/store'
import { useSavedState } from '../saved/useSaved'
import { useSiteNotice } from '../status/statusApi'
import { SystemStatusBanner } from '../status/SystemStatusBanner'
import styles from './Layout.module.css'

export function Layout({ children }: { children: ReactNode }) {
  const saved = liveItems(useSavedState()).length
  const auth = useAuth()
  const health = useHealth(auth.status === 'signedIn').data
  const notice = useSiteNotice().data
  const dotClass =
    notice?.active && notice.level === 'error'
      ? styles.dotError
      : notice?.active || health?.status === 'offline'
        ? styles.dotWarn
        : health?.status === 'online'
          ? styles.dotOnline
          : null

  return (
    <>
      <header className={styles.header}>
        <Link to="/" className={styles.home}>
          DTIC archive search
        </Link>
        <Link to="/saved" className={styles.nav}>
          Saved{saved > 0 ? ` (${saved.toLocaleString('en-US')})` : ''}
        </Link>
        <Link to="/status" className={styles.navStatus}>
          {dotClass && <span className={`${styles.statusDot} ${dotClass}`} aria-hidden="true" />}
          Status
        </Link>
        <AccountMenu />
      </header>
      <SystemStatusBanner />
      <main className={styles.main}>{children}</main>
    </>
  )
}
