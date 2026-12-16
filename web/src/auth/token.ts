/**
 * The access token for /api/* calls, kept out of the API client's imports: the sign-in code
 * (oidc-client-ts) is a lazy chunk that registers a source here once it has loaded.
 *
 * The broker accepts the Cognito ACCESS token only (token_use = access). A token it refuses is
 * a 401 `unauthorized`, never a fall-back to anonymous: the client reports it here and the
 * sign-in state becomes "expired".
 */
type Source = () => Promise<string | null>

let source: Source | null = null
const expiredListeners = new Set<() => void>()

export function setTokenSource(s: Source | null): void {
  source = s
}

export async function accessToken(): Promise<string | null> {
  return source ? source() : null
}

export function onTokenRefused(listener: () => void): () => void {
  expiredListeners.add(listener)
  return () => expiredListeners.delete(listener)
}

export function reportTokenRefused(): void {
  for (const l of expiredListeners) l()
}

/** Thrown by the token source when the sign-in can no longer give a token. */
export class TokenUnavailable extends Error {}
