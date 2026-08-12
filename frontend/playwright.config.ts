import { defineConfig, devices } from '@playwright/test';

const e2eDatabaseUrl = 'sqlite:///./.e2e-chitral.db';
const e2eEncryptionKey = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=';
const backendEnvironment =
  `DATABASE_URL=${e2eDatabaseUrl} DATASOURCE_ENCRYPTION_KEY=${e2eEncryptionKey} ` +
  'GENERATION_SPECS_ENABLED=true TEMPORAL_GENERATION_ENABLED=true ' +
  'JOURNEY_GENERATION_ENABLED=true GENERATION_PREVIEW_ENABLED=true';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 1,
  workers: 1,
  reporter: 'html',

  use: {
    baseURL: 'http://localhost:5173',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },

  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],

  webServer: [
    {
      command:
        `cd ../backend && ${backendEnvironment} uv run python scripts/seed_marketing.py --reset-program-state ` +
        `&& ${backendEnvironment} uv run run.py`,
      url: 'http://localhost:8000/health',
      reuseExistingServer: false,
      timeout: 30_000,
    },
    {
      command: 'npm run dev',
      url: 'http://localhost:5173',
      reuseExistingServer: false,
      timeout: 15_000,
    },
  ],
});
