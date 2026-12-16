/**
 * The sign-in code (a lazy chunk): oidc-client-ts against the Cognito pool, authorization
 * code + PKCE (S256), public client (no secret).
 *
 * Tokens: the access token goes to /api/* (the broker accepts token_use = access only). The
 * oidc-client-ts user (with the refresh token) is in sessionStorage: a reload keeps the
 * sign-in in this tab only; no localStorage, no cookie. Access tokens live 15 min; the
 * refresh token (12 h) renews them without a page change (automaticSilentRenew uses the
 * refresh token, no iframe). No session monitor (it needs an iframe on the issuer).
 */
import { UserManager, WebStorageStateStore, type User } from 'oidc-client-ts'
import type { AuthConfig } from './config'

export type { User }

export function createManager(cfg: AuthConfig): UserManager {
  const home = `${window.location.origin}/`
  return new UserManager({
    authority: cfg.issuer,
    client_id: cfg.clientId,
    redirect_uri: home,
    post_logout_redirect_uri: home,
    response_type: 'code',
    scope: 'openid email profile',
    userStore: new WebStorageStateStore({ store: window.sessionStorage }),
    stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
    automaticSilentRenew: true,
    monitorSession: false,
    loadUserInfo: false,
    revokeTokenTypes: ['refresh_token'],
  })
}

/** Cognito's /logout: client_id + logout_uri (a registered URL), not the OIDC end-session params. */
export function logoutUrl(cfg: AuthConfig): string {
  const q = new URLSearchParams({ client_id: cfg.clientId, logout_uri: `${window.location.origin}/` })
  return `${cfg.loginUrl}/logout?${q}`
}
