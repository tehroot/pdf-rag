import { ApiFailure } from '../api/client'

/** The text a person reads for a failed call. Contract messages are fixed, user-facing texts. */
export function failureText(error: unknown): string {
  if (error instanceof ApiFailure) {
    if (error.code === 'network') return 'The search service did not answer. Try again in a moment.'
    if (error.code === 'unexpected') return `The request failed (HTTP ${error.status}).`
    return error.message
  }
  return 'The request failed.'
}
