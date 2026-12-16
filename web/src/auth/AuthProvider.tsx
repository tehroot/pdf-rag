import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import { authConfig, hasStoredUser, safeReturnPath, type AuthConfig } from './config'
import { AuthContext, type AuthStatus } from './context'
import { onTokenRefused, setTokenSource, TokenUnavailable } from './token'

type OidcModule = typeof import('./oidc')
type Manager = ReturnType<OidcModule['createManager']>

export function AuthProvider({
  children,
  config = authConfig,
}: {
  children: ReactNode
  config?: AuthConfig | null
}) {
  const navigate = useNavigate()
  const [status, setStatus] = useState<AuthStatus>(config ? 'loading' : 'disabled')
  const [email, setEmail] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const manager = useRef<Promise<{ mod: OidcModule; mgr: Manager }> | null>(null)
  // the broker refused the token, or the refresh failed: no token until the person acts
  const expired = useRef(false)

  const load = useCallback(() => {
    if (!config) throw new Error('no sign-in config')
    manager.current ??= import('./oidc').then((mod) => ({ mod, mgr: mod.createManager(config) }))
    return manager.current
  }, [config])

  const signedIn = useCallback(async (mgr: Manager) => {
    const user = await mgr.getUser()
    expired.current = false
    setEmail(typeof user?.profile.email === 'string' ? user.profile.email : null)
    setStatus('signedIn')
    setTokenSource(async () => {
      if (expired.current) throw new TokenUnavailable()
      let u = await mgr.getUser()
      if (u?.expired) u = await mgr.signinSilent().catch(() => null)
      if (!u || u.expired) {
        expired.current = true
        setStatus('expired')
        throw new TokenUnavailable()
      }
      return u.access_token
    })
  }, [])

  // start: the callback of a sign-in, or a user stored in this tab, or signed out
  useEffect(() => {
    if (!config) return
    let gone = false
    const params = new URLSearchParams(window.location.search)
    const run = async () => {
      if (params.has('code') && params.has('state')) {
        const { mgr } = await load()
        try {
          const user = await mgr.signinRedirectCallback()
          if (gone) return
          await signedIn(mgr)
          navigate(safeReturnPath((user.state as { returnTo?: unknown } | undefined)?.returnTo), {
            replace: true,
          })
        } catch {
          if (gone) return
          setProblem('The sign-in did not complete. Try again.')
          setStatus('signedOut')
          navigate('/', { replace: true })
        }
        return
      }
      if (params.has('error') && params.has('state')) {
        setProblem('The sign-in did not complete. Try again.')
        setStatus('signedOut')
        navigate('/', { replace: true })
        return
      }
      if (!hasStoredUser()) {
        setStatus('signedOut')
        return
      }
      const { mgr } = await load()
      let user = await mgr.getUser()
      if (user?.expired) user = await mgr.signinSilent().catch(() => null)
      if (gone) return
      if (user && !user.expired) await signedIn(mgr)
      else {
        await mgr.removeUser()
        setStatus('signedOut')
      }
    }
    void run()
    return () => {
      gone = true
    }
    // once per page load
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // a 401 from the broker: the sign-in has expired (never a silent fall-back to anonymous)
  useEffect(
    () =>
      onTokenRefused(() => {
        if (status !== 'signedIn') return
        expired.current = true
        setStatus('expired')
      }),
    [status],
  )

  const signIn = useCallback(() => {
    setProblem(null)
    void load().then(({ mgr }) =>
      mgr.signinRedirect({ state: { returnTo: window.location.pathname + window.location.search } }),
    )
  }, [load])

  const signOut = useCallback(() => {
    void load().then(async ({ mod, mgr }) => {
      await mgr.revokeTokens(['refresh_token']).catch(() => {})
      await mgr.removeUser()
      setTokenSource(null)
      expired.current = false
      if (config) window.location.assign(mod.logoutUrl(config))
    })
  }, [load, config])

  const value = useMemo(
    () => ({ status, email, problem, signIn, signOut }),
    [status, email, problem, signIn, signOut],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
