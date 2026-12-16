import { defineConfig, devices } from '@playwright/test'

/**
 * Local e2e against the REAL stack: vite dev (with the broker proxy) → ssh tunnel →
 * server-search on the C240 (web/README.md). Not for CI. One worker: the LAN run is sequential.
 */
export default defineConfig({
  testDir: 'e2e',
  testMatch: /live\.spec\.ts$/,
  workers: 1,
  timeout: 180_000,
  expect: { timeout: 60_000 },
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:5175', trace: 'retain-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'npm run dev',
    url: 'http://127.0.0.1:5175',
    reuseExistingServer: true,
    timeout: 120_000,
  },
})
