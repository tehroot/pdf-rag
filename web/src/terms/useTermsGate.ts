import { useSyncExternalStore } from 'react'
import { useHealth } from '../api/queries'
import { useAuth } from '../auth/context'
import { TERMS_VERSION, acceptedHere, storeTerms, subscribeTerms } from './terms'

/**
 * Whether the search form may show (plan search-terms-v1 §4):
 * - 'accepted': this browser accepted the current version, or the signed-in account did
 *   (GET /api/health terms_accepted);
 * - 'pending': a signed-in caller whose health answer has not come yet (no gate flash);
 * - 'gate': show the terms panel in place of the search form.
 */
export type TermsState = 'accepted' | 'pending' | 'gate'

export function useTermsGate(): { state: TermsState; accept: () => void } {
  const here = useSyncExternalStore(subscribeTerms, acceptedHere, () => false)
  const auth = useAuth()
  const signedIn = auth.status === 'signedIn'
  const health = useHealth(signedIn)
  let state: TermsState = 'gate'
  if (here) state = 'accepted'
  else if (auth.status === 'loading') state = 'pending'
  else if (signedIn) {
    if (health.data?.terms_accepted === TERMS_VERSION) state = 'accepted'
    else if (health.isPending) state = 'pending'
  }
  return { state, accept: storeTerms }
}
