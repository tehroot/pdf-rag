import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { lazy, Suspense } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router'
import { AuthProvider } from '../auth/AuthProvider'
import { PageView } from '../overlay/PageView'
import { SavedPage } from '../saved/SavedPage'
import { SearchPage } from '../search/SearchPage'
import { StatusPage } from '../status/StatusPage'
import { TermsPage } from '../terms/TermsPage'
import { Layout } from './Layout'

/**
 * The owner query-log view (plan owner-query-log-v1, V1): dev builds only. Its data comes from
 * `ownerlog serve` on the loopback address. In a production build the condition is false at
 * build time, so the route and its chunk are not in the bundle (V3 adds the site route).
 */
const OwnerPage = import.meta.env.DEV ? lazy(() => import('../owner/OwnerPage')) : null

export function AppRoutes() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<SearchPage />} />
        <Route path="/page/:docId/:page" element={<PageView />} />
        <Route path="/terms" element={<TermsPage />} />
        {OwnerPage && (
          <Route
            path="/owner"
            element={
              <Suspense fallback={null}>
                <OwnerPage />
              </Suspense>
            }
          />
        )}
        <Route path="/saved" element={<SavedPage />} />
        <Route path="/status" element={<StatusPage />} />
        <Route path="*" element={<p>Page not found.</p>} />
      </Routes>
    </Layout>
  )
}

export function App({ client = new QueryClient() }: { client?: QueryClient }) {
  return (
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
