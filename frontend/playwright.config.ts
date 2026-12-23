import { defineConfig, devices } from '@playwright/test'

// Browser tests run against the synthetic demo only, never against the internal dashboard.
//   npm run e2e                     demo reviewers may decide (the demo resets itself)
//   DEMO_READ_ONLY=1 npm run e2e    the default of the public demo: look, don't decide
//   E2E_RUNNING=1 npm run e2e       tests what already runs on ports 5174 and 8001 (containers)
//   SCREENSHOTS=folder npm run e2e  only takes screenshots
const python = process.env.PYTHON ?? (process.platform === 'win32' ? '..\\.venv\\Scripts\\python' : 'python')
const reviews = process.env.DEMO_READ_ONLY ? '' : ' --reviews'

export default defineConfig({
  testDir: 'e2e',
  testMatch: process.env.SCREENSHOTS ? 'screenshots.ts' : '*.spec.ts',
  workers: 1, // the tests share one demo database
  forbidOnly: Boolean(process.env.CI),
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:5174', trace: 'retain-on-failure' },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'mobile', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } } },
  ],
  webServer: process.env.E2E_RUNNING ? undefined : [
    {
      command: `${python} ../scripts/demo_local.py${reviews}`,
      url: 'http://127.0.0.1:8001/api/v1/meta',
      stderr: process.env.DEBUG ? 'pipe' : 'ignore', // one log line per request
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
    {
      command: 'npm run build && npx vite preview --mode demo',
      url: 'http://127.0.0.1:5174',
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
})
