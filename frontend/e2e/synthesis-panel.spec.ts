import { test, expect, type APIRequestContext } from '@playwright/test';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const MARKETING_DB = path.resolve(__dirname, '../../data/marketing_seed.db');
const API = 'http://localhost:8000/api';

async function createSource(request: APIRequestContext, name: string): Promise<string> {
  const resp = await request.post(`${API}/datasources`, {
    data: {
      name,
      connector_type: 'sqlite',
      config: { connector_type: 'sqlite', db_path: MARKETING_DB },
      database: 'main',
      schema_name: 'main',
    },
  });
  expect(resp.status()).toBe(201);
  return (await resp.json()).id;
}

test.describe('Synthesis Panel – simplified flow', () => {
  let sourceId: string;
  let sourceName: string;

  test.beforeEach(async ({ page, request }) => {
    sourceName = `e2e-mkt-${Date.now()}`;
    sourceId = await createSource(request, sourceName);

    await page.goto('/');
    await expect(page.getByText('SynthLayer')).toBeVisible({ timeout: 10_000 });
    await page.getByText('Synthesize', { exact: true }).click();
    await expect(page.getByText('Generate Synthetic Data').first()).toBeVisible();
  });

  test.afterEach(async ({ request }) => {
    await request.delete(`${API}/datasources/${sourceId}`);
  });

  test('saved source appears in dropdown; Generate Data gated on source + tables', async ({ page }) => {
    const generate = page.getByTestId('generate-button');
    await expect(generate).toBeDisabled();

    const select = page.getByTestId('datasource-select');
    await expect(select.locator(`option[value="${sourceId}"]`)).toHaveCount(1);
    await select.selectOption(sourceId);
    await expect(generate).toBeDisabled(); // still no tables

    const firstCheckbox = page.locator('input[type="checkbox"]').first();
    await firstCheckbox.check();
    await expect(generate).toBeEnabled();
  });

  test('three-table cap disables remaining checkboxes', async ({ page }) => {
    await page.getByTestId('datasource-select').selectOption(sourceId);

    const checkboxes = page.locator('input[type="checkbox"]');
    for (let i = 0; i < 3; i++) {
      await checkboxes.nth(i).check();
    }
    await expect(page.getByTestId('table-counter')).toHaveText('3/3 selected');
    await expect(checkboxes.nth(3)).toBeDisabled();

    // unchecking frees a slot
    await checkboxes.nth(0).uncheck();
    await expect(checkboxes.nth(3)).toBeEnabled();
  });

  test('readiness summary appears after first table selection', async ({ page }) => {
    await expect(page.getByTestId('readiness-summary')).toHaveCount(0);
    await page.locator('input[type="checkbox"]').first().check();
    await expect(page.getByTestId('readiness-summary')).toBeVisible();
    await expect(page.getByText('What will be preserved')).toBeVisible();
  });

  test('table search filters the list', async ({ page }) => {
    await page.getByTestId('table-search').fill('customers');
    const rows = page.locator('input[type="checkbox"]');
    await expect(rows).toHaveCount(1);
    // the single remaining row is the customers table
    await rows.first().check();
    await expect(page.getByTestId('table-counter')).toHaveText('1/3 selected');
  });

  test('seed knobs live under the Advanced disclosure', async ({ page }) => {
    await expect(page.getByTestId('seed-input')).toHaveCount(0); // collapsed
    await page.getByTestId('advanced-toggle').click();

    const seedInput = page.getByTestId('seed-input');
    await expect(seedInput).toBeVisible();
    await expect(seedInput).toHaveValue('');
    await page.getByTestId('seed-randomize').click();
    const value = await seedInput.inputValue();
    expect(Number.parseInt(value, 10)).toBeGreaterThanOrEqual(0);
    await expect(page.getByText(/Same seed reproduces identical output/)).toBeVisible();
  });
});
