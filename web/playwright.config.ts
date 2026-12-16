import { defineConfig, devices } from '@playwright/test'

/**
 * CI e2e: the built app (vite preview) with a MOCKED API. page.route serves the fixtures in
 * e2e/fixtures/, which e2e/fixtures.test.ts validates against openapi/search-v1.yaml.
 * No LAN stack is needed. The real-stack run is playwright.live.config.ts.
 */
export default defineConfig({
  testDir: 'e2e',
  testMatch: /mocked\.spec\.ts$/,
  fullyParallel: true,
  // The map tests render WebGL in software (SwiftShader), which is CPU-bound: more parallel
  // browsers make each one slower than the default 5 s expect timeout. Fewer workers and 10 s.
  workers: process.env.CI ? 2 : 3,
  expect: { timeout: 10_000 },
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: { baseURL: 'http://127.0.0.1:4175', trace: 'retain-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'npm run build && npm run preview',
    url: 'http://127.0.0.1:4175',
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
})
