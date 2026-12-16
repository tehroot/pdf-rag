import { createContext, useContext } from 'react'

export type AuthStatus = 'disabled' | 'loading' | 'signedOut' | 'signedIn' | 'expired'

export interface Auth {
  status: AuthStatus
  email: string | null
  /** a sign-in that failed (the callback); shown once */
  problem: string | null
  signIn: () => void
  signOut: () => void
}

export const AuthContext = createContext<Auth>({
  status: 'disabled',
  email: null,
  problem: null,
  signIn: () => {},
  signOut: () => {},
})

export const useAuth = () => useContext(AuthContext)
