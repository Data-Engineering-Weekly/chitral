import { test, expect } from '@playwright/test';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const MARKETING_DB = path.resolve(__dirname, '../../data/marketing_seed.db');
const API = 'http://localhost:8000/api';

test.describe('Connect Source – saved data sources', () => {
  let sourceName: string;

  test.beforeEach(async ({ page }) => {
    sourceName = `e2e-src-${Date.now()}`;
    await page.goto('/');
    await expect(page.getByText('SynthLayer')).toBeVisible({ timeout: 10_000 });
    await page.getByText('Connect Source', { exact: true }).click();
    await expect(page.getByText('Connect a Data Source')).toBeVisible();
  });

  test.afterEach(async ({ request }) => {
    // cleanup by name (id unknown if the test failed mid-way)
    const list = await request.get(`${API}/datasources`);
    for (const s of await list.json()) {
      if (s.name === sourceName) {
        await request.delete(`${API}/datasources/${s.id}`);
      }
    }
  });

  test('test → save → use → delete round trip', async ({ page }) => {
    // SQLite is the default tab; test the connection
    await page.getByPlaceholder('/path/to/database.db').fill(MARKETING_DB);
    await page.getByRole('button', { name: 'Test Connection' }).click();
    await expect(page.getByText(/Connected — \d+ table\(s\) found/)).toBeVisible();

    // Save as data source
    await page.getByTestId('save-source-name').fill(sourceName);
    await page.getByTestId('save-source-button').click();
    await expect(page.getByTestId('source-saved-confirmation')).toBeVisible();

    // It appears in the saved list
    await expect(page.getByTestId(`saved-source-${sourceName}`)).toBeVisible();

    // Use → jumps to browse with the marketing tables (no credentials re-entry)
    await page.getByTestId(`saved-source-use-${sourceName}`).click();
    await expect(page.getByText('customers', { exact: true })).toBeVisible();
    await expect(page.getByText('campaigns', { exact: true })).toBeVisible();

    // Back, then delete with inline confirm
    await page.getByText('← Back').click();
    await page.getByTestId(`saved-source-delete-${sourceName}`).click();
    await page.getByText('Confirm', { exact: true }).click();
    await expect(page.getByTestId(`saved-source-${sourceName}`)).toHaveCount(0);
  });

  test('duplicate name shows inline error', async ({ page, request }) => {
    const resp = await request.post(`${API}/datasources`, {
      data: {
        name: sourceName,
        connector_type: 'sqlite',
        config: { connector_type: 'sqlite', db_path: MARKETING_DB },
        database: 'main',
        schema_name: 'main',
      },
    });
    expect(resp.status()).toBe(201);

    await page.getByPlaceholder('/path/to/database.db').fill(MARKETING_DB);
    await page.getByRole('button', { name: 'Test Connection' }).click();
    await expect(page.getByText(/Connected — \d+ table\(s\) found/)).toBeVisible();

    await page.getByTestId('save-source-name').fill(sourceName);
    await page.getByTestId('save-source-button').click();
    await expect(page.getByText('A data source with that name already exists.')).toBeVisible();
  });
});
