/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'
import { brokerProxy } from './dev/brokerProxy.ts'

const DEV_PORT = 5175
const PREVIEW_PORT = 4175

// SEARCH_API_PROXY: the server-search root for dev (environment or the git-ignored .env.local).
// Default: an ssh tunnel to the C240 on this machine (web/README.md).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, import.meta.dirname, '')
  const target = env.SEARCH_API_PROXY || 'http://127.0.0.1:8085'
  return {
    plugins: [react(), brokerProxy({ target })],
    // loopback only: the proxy imitates the broker for this machine, not for the network
    server: { host: '127.0.0.1', port: DEV_PORT, strictPort: true },
    preview: { host: '127.0.0.1', port: PREVIEW_PORT, strictPort: true },
    test: {
      include: ['tests/**/*.test.{ts,tsx}', 'dev/**/*.test.ts', 'e2e/**/*.test.ts'],
      environment: 'node',
    },
  }
})
