/**
 * Sign-in config from the build (VITE_AUTH_*). An empty value builds an app with no sign-in:
 * no Sign in button, every call anonymous.
 */
export interface AuthConfig {
  /** the Cognito pool issuer (cognito-idp); discovery gives the auth.dtic endpoints */
  issuer: string
  clientId: string
  /** the Cognito login domain; its /logout ends the Cognito session */
  loginUrl: string
}

function read(): AuthConfig | null {
  const issuer = (import.meta.env.VITE_AUTH_ISSUER ?? '').trim()
  const clientId = (import.meta.env.VITE_AUTH_CLIENT_ID ?? '').trim()
  const loginUrl = (import.meta.env.VITE_AUTH_LOGIN_URL ?? '').trim().replace(/\/$/, '')
  return issuer && clientId && loginUrl ? { issuer, clientId, loginUrl } : null
}

export const authConfig: AuthConfig | null = read()

/** sessionStorage keys of oidc-client-ts: a stored user means a sign-in in this tab. */
export const hasStoredUser = (): boolean => {
  try {
    for (let i = 0; i < sessionStorage.length; i++)
      if (sessionStorage.key(i)?.startsWith('oidc.user:')) return true
  } catch {
    // storage blocked: no stored user
  }
  return false
}

/** A return path after the sign-in: only a path in this app (no other origin). */
export function safeReturnPath(p: unknown): string {
  return typeof p === 'string' && p.startsWith('/') && !p.startsWith('//') && !p.includes('\\') ? p : '/'
}
