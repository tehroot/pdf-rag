import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Route, Routes } from 'react-router'
import { AuthProvider } from '../auth/AuthProvider'
import { PageView } from '../overlay/PageView'
import { SearchPage } from '../search/SearchPage'
import { TermsPage } from '../terms/TermsPage'
import { Layout } from './Layout'

export function AppRoutes() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<SearchPage />} />
        <Route path="/page/:docId/:page" element={<PageView />} />
        <Route path="/terms" element={<TermsPage />} />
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
