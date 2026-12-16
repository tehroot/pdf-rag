import { useAuth } from './context'
import styles from '../app/Layout.module.css'

/** The header's sign-in control. Nothing when the build has no sign-in config. */
export function AccountMenu() {
  const auth = useAuth()
  if (auth.status === 'disabled' || auth.status === 'loading') return null
  return (
    <div className={styles.account}>
      {auth.problem && <span className={styles.accountNote}>{auth.problem}</span>}
      {auth.status === 'signedOut' && (
        <button type="button" className={styles.accountButton} onClick={auth.signIn}>
          Sign in
        </button>
      )}
      {auth.status === 'signedIn' && (
        <>
          <span className={styles.accountName}>{auth.email ?? 'Signed in'}</span>
          <button type="button" className={styles.accountButton} onClick={auth.signOut}>
            Sign out
          </button>
        </>
      )}
      {auth.status === 'expired' && (
        <>
          <span className={styles.accountNote}>Your sign-in has expired.</span>
          <button type="button" className={styles.accountButton} onClick={auth.signIn}>
            Sign in again
          </button>
          <button type="button" className={styles.accountButton} onClick={auth.signOut}>
            Sign out
          </button>
        </>
      )}
    </div>
  )
}
