import { ApiFailure } from '../api/client'

/** A clock time in the person's time zone, for example "01:00". */
export function localTime(epochSeconds: number): string {
  return new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

/**
 * A wait for a person: seconds below 90 s, else whole minutes rounded up (the WAF's fixed
 * Retry-After is 310 s with the Pro plan's 5-minute window: "about 6 min", not "about 310 s").
 */
export function waitText(seconds: number | null): string {
  const s = Math.max(1, Math.ceil(seconds ?? 310))
  return s < 90 ? `${s} s` : `${Math.ceil(s / 60)} min`
}

/** What the failed call was for: the quota text names searches or page views. */
export type CallKind = 'search' | 'page'

/** A busy service (a limit for a short time), not a fault: shown in the status style. */
export function busy(error: unknown): boolean {
  return (
    error instanceof ApiFailure &&
    (error.code === 'throttled' || error.code === 'busy' || error.code === 'rate_limited')
  )
}

/** The text a person reads for a failed call (5d §3). */
export function failureText(error: unknown, kind: CallKind = 'search'): string {
  if (!(error instanceof ApiFailure)) return 'The request failed.'
  switch (error.code) {
    case 'network':
      return 'The search service did not answer. Try again in a moment.'
    case 'timeout':
      return 'The search takes longer than usual. Try again later.'
    case 'unauthorized':
      return 'Your sign-in has expired. Sign in again.'
    case 'auth_required':
      return 'This query requires a signed-in account. Sign in to search restricted topics.'
    case 'quota_exceeded': {
      const what = kind === 'search' ? 'searches' : 'page views'
      const used =
        error.limit != null
          ? `You used your ${error.limit} ${what} for today.`
          : `You used your ${what} for today.`
      const reset =
        error.resetAt != null
          ? ` The limit resets at ${localTime(error.resetAt)}.`
          : error.retryAfter != null
            ? ` The limit resets in ${Math.ceil(error.retryAfter / 3600)} h.`
            : ''
      return used + reset
    }
    case 'home_offline':
      return 'Search is offline right now. The map still works.'
    case 'busy':
      return error.retryAfter != null
        ? `The search service is busy. Try again in ${error.retryAfter} s.`
        : 'The search service is busy. Try again in a few seconds.'
    case 'throttled':
      return 'The search service is busy. Try again in a few seconds.'
    case 'rate_limited':
      return `You sent many requests in a short time. Try again in about ${waitText(error.retryAfter)}.`
    case 'backend_unavailable':
      return 'A part of the search service is not available. Try again later.'
    case 'unexpected':
      return `The request failed (HTTP ${error.status}).`
    default:
      // the contract's fixed, user-facing texts
      return error.message
  }
}
