import { defineConfig, devices } from '@playwright/test'

const HOST_PORT = Number(process.env.PURRCY_E2E_HOST_PORT || 18787)
const SPA_PORT = Number(process.env.PURRCY_E2E_SPA_PORT || 4173)

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: {
    timeout: 10_000,
  },
  reporter: process.env.CI ? [['github'], ['list']] : [['list']],
  use: {
    baseURL: `http://127.0.0.1:${SPA_PORT}`,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    viewport: { width: 1280, height: 800 },
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: `uv run --directory ../backend python tests/e2e_server.py --host-port ${HOST_PORT} --spa-port ${SPA_PORT}`,
    url: `http://127.0.0.1:${HOST_PORT}/api/health`,
    reuseExistingServer: false,
    timeout: 30_000,
  },
})
