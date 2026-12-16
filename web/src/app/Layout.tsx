import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { AccountMenu } from '../auth/AccountMenu'
import styles from './Layout.module.css'

export function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      <header className={styles.header}>
        <Link to="/" className={styles.home}>
          DTIC archive search
        </Link>
        <AccountMenu />
      </header>
      <main className={styles.main}>{children}</main>
    </>
  )
}
