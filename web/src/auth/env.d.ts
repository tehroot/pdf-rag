/// <reference types="vite/client" />

// Owner login config (repository variables in the release build; public in the built app).
interface ImportMetaEnv {
  readonly VITE_AUTH_ISSUER?: string
  readonly VITE_AUTH_CLIENT_ID?: string
  readonly VITE_AUTH_LOGIN_URL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
