import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { AccountMenu } from '../auth/AccountMenu'
import { liveItems } from '../saved/store'
import { useSavedState } from '../saved/useSaved'
import styles from './Layout.module.css'

export function Layout({ children }: { children: ReactNode }) {
  const saved = liveItems(useSavedState()).length
  return (
    <>
      <header className={styles.header}>
        <Link to="/" className={styles.home}>
          DTIC archive search
        </Link>
        <Link to="/saved" className={styles.nav}>
          Saved{saved > 0 ? ` (${saved.toLocaleString('en-US')})` : ''}
        </Link>
        <AccountMenu />
      </header>
      <main className={styles.main}>{children}</main>
    </>
  )
}
