/// <reference types="vitest/config" />
import fs from 'node:fs'
import path from 'node:path'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'
import { brokerProxy } from './dev/brokerProxy.ts'
import { mapDir, mapStatic } from './dev/mapStatic.ts'

const DEV_PORT = 5175
const PREVIEW_PORT = 4175

/**
 * The Content-Security-Policy of the public site: csp.txt (one line), the single source for the
 * production security headers (worker C). The preview server sends it, so the built app runs
 * under the production CSP in the e2e (dev cannot: Vite's dev client needs inline scripts).
 */
function csp(): string {
  const text = fs.readFileSync(path.join(import.meta.dirname, 'csp.txt'), 'utf8').trim()
  if (text.includes('\n')) throw new Error('csp.txt must be one line')
  return text
}

// SEARCH_API_PROXY: the server-search root for dev; MAP_DATA_DIR: the public map files.
// Both from the environment or the git-ignored .env.local (web/README.md).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, import.meta.dirname, '')
  const target = env.SEARCH_API_PROXY || 'http://127.0.0.1:8085'
  return {
    plugins: [react(), brokerProxy({ target }), mapStatic(mapDir(import.meta.dirname, env.MAP_DATA_DIR))],
    // loopback only: the proxy imitates the broker for this machine, not for the network
    // /owner-data: the owner exports from `ownerlog serve` (loopback; dev server only, never preview)
    server: {
      host: '127.0.0.1',
      port: DEV_PORT,
      strictPort: true,
      proxy: { '/owner-data': { target: env.OWNERLOG_URL || 'http://127.0.0.1:8766', changeOrigin: false } },
    },
    preview: {
      host: '127.0.0.1',
      port: PREVIEW_PORT,
      strictPort: true,
      headers: { 'Content-Security-Policy': csp() },
    },
    test: {
      include: ['tests/**/*.test.{ts,tsx}', 'dev/**/*.test.ts', 'e2e/**/*.test.ts'],
      environment: 'node',
    },
  }
})
