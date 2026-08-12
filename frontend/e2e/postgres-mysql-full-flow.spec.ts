/**
 * Pre-PR verification: full Postgres/MySQL UI flows (connect → import → synthesize → download).
 * Requires: make test-db-up && python scripts/seed_e2e_dbs.py
 */
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const API = 'http://localhost:8000/api';
const SQLITE_DB = path.resolve(__dirname, '../../test_data.db');
const RUN_LIVE_CONNECTOR_E2E = process.env.RUN_CONNECTOR_E2E === '1';

const PG = {
  connector_type: 'postgres' as const,
  host: 'localhost',
  port: 5433,
  user: 'chitral',
  password: 'chitral',
  database: 'chitral_test',
  sslmode: 'disable',
};

const MY = {
  connector_type: 'mysql' as const,
  host: 'localhost',
  port: 3307,
  user: 'chitral',
  password: 'chitral',
  database: 'chitral_test',
  ssl: false,
};

async function fillPostgresForm(
  page: Page,
  creds: { host: string; port: number; user: string; password: string; database: string },
) {
  await page.getByRole('textbox', { name: 'localhost' }).fill(creds.host);
  await page.getByPlaceholder('5432').fill(String(creds.port));
  await page.getByPlaceholder('postgres').fill(creds.user);
  await page.getByPlaceholder('••••••••').fill(creds.password);
  await page.getByPlaceholder('mydb').fill(creds.database);
  await page.locator('select').filter({ hasText: 'prefer' }).selectOption('disable');
}

async function fillMySQLForm(
  page: Page,
  creds: { host: string; port: number; user: string; password: string; database: string },
) {
  await page.getByRole('textbox', { name: 'localhost' }).fill(creds.host);
  await page.getByPlaceholder('3306').fill(String(creds.port));
  await page.getByPlaceholder('root').fill(creds.user);
  await page.getByPlaceholder('••••••••').fill(creds.password);
  await page.getByPlaceholder('mydb').fill(creds.database);
}

async function inferViaApi(
  request: APIRequestContext,
  connector: 'postgres' | 'mysql',
  creds: typeof PG | typeof MY,
  schema: string,
) {
  const res = await request.post(`${API}/connectors/${connector}/infer-relationships`, {
    data: {
      credentials: creds,
      database: creds.database,
      schema_name: schema,
      table_names: ['users', 'orders'],
    },
  });
  expect(res.ok()).toBeTruthy();
  const body = await res.json();
  expect(body.relationships.length).toBeGreaterThanOrEqual(1);
}

async function cleanupE2eTables(request: APIRequestContext) {
  const datasets = await request.get(`${API}/datasets?limit=10000`);
  const body = await datasets.json();
  const items = Array.isArray(body) ? body : body.items ?? [];
  const toDelete = items.filter(
    (ds: { name: string }) => ds.name === 'users' || ds.name === 'orders',
  );

  const rels = await request.get(`${API}/relationships`);
  const relList = await rels.json();
  for (const rel of relList) {
    if (
      toDelete.some(
        (ds: { id: string }) => ds.id === rel.source_id || ds.id === rel.target_id,
      )
    ) {
      await request.delete(`${API}/relationships/${rel.id}`);
    }
  }
  for (const ds of toDelete) {
    await request.delete(`${API}/datasets/${ds.id}`);
  }
}

async function connectImportSynthesize(
  page: Page,
  request: APIRequestContext,
  opts: {
    tab: 'Postgres' | 'MySQL';
    creds: typeof PG | typeof MY;
    connector: 'postgres' | 'mysql';
    schema: string;
    sourceName: string;
  },
) {
  const { tab, creds, connector, schema, sourceName } = opts;

  await cleanupE2eTables(request);

  await page.goto('/');
  await expect(page.getByText('Chitral')).toBeVisible({ timeout: 15_000 });
  await page.getByText('Connect Source', { exact: true }).click();
  await page.getByRole('button', { name: tab, exact: true }).click();

  if (connector === 'postgres') {
    await fillPostgresForm(page, creds);
  } else {
    await fillMySQLForm(page, creds);
  }
  await page.getByRole('button', { name: 'Test Connection' }).click();
  await expect(page.getByText(/Connected ✓/)).toBeVisible({ timeout: 20_000 });

  await inferViaApi(request, connector, creds, schema);

  if (connector === 'postgres') {
    await page.getByPlaceholder('public').fill(schema);
  }

  await page.getByTestId('save-source-name').fill(sourceName);
  await page.getByTestId('save-source-button').click();
  await expect(page.getByTestId('source-saved-confirmation')).toBeVisible();

  await page.getByRole('button', { name: 'Browse Schema →' }).click();
  await expect(page.getByText('users', { exact: true })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText('orders', { exact: true })).toBeVisible();

  await page.getByText('Select All').click();
  await page.getByRole('button', { name: /Import 2 Tables/ }).click();
  await page.getByRole('button', { name: 'Import to Canvas' }).click();

  // Import writes datasets to the backend; canvas reloads from /spec on refresh.
  // Block debounced POST /spec autosave — it can wipe inferred FK relationships.
  await page.route('**/spec', async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
      return;
    }
    await route.continue();
  });

  await expect(page.getByText('Connect a Data Source')).toBeHidden({ timeout: 10_000 });
  await page.reload();
  await expect(page.getByText('Chitral')).toBeVisible({ timeout: 15_000 });

  await expect(page.locator('.react-flow__node').filter({ hasText: 'users' })).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.locator('.react-flow__node').filter({ hasText: 'orders' })).toBeVisible();

  const rels = await request.get(`${API}/relationships`);
  const relList = await rels.json();
  expect(relList.length).toBeGreaterThanOrEqual(1);

  await page.waitForTimeout(2000);

  await page.getByText('Synthesize', { exact: true }).click();
  await expect(page.getByText('Generate Synthetic Data').first()).toBeVisible();

  const sources = await request.get(`${API}/datasources`);
  const source = (await sources.json()).find((s: { name: string }) => s.name === sourceName);
  expect(source).toBeTruthy();

  await page.getByTestId('datasource-select').selectOption(source.id);
  await page.locator('label').filter({ hasText: /^users$/ }).locator('input[type="checkbox"]').check();

  const downloadPromise = page.waitForEvent('download', { timeout: 120_000 });
  await page.getByTestId('generate-button').click();
  await expect(page.getByText('Complete')).toBeVisible({ timeout: 120_000 });
  await expect(page.getByText('Quality Score')).toBeVisible();

  await page.getByRole('link', { name: /Download Synthetic Data/i }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.zip$/i);
}

test.describe('Pre-PR: Postgres full UI flow', () => {
  test.skip(!RUN_LIVE_CONNECTOR_E2E, 'Set RUN_CONNECTOR_E2E=1 after make test-db-up');

  test('connect → infer → import → synthesize → download', async ({ page, request }) => {
    test.setTimeout(180_000);
    const sourceName = `e2e-pg-${Date.now()}`;
    try {
      await connectImportSynthesize(page, request, {
        tab: 'Postgres',
        creds: PG,
        connector: 'postgres',
        schema: 'public',
        sourceName,
      });
    } finally {
      const list = await request.get(`${API}/datasources`);
      for (const s of await list.json()) {
        if (s.name === sourceName) await request.delete(`${API}/datasources/${s.id}`);
      }
    }
  });
});

test.describe('Pre-PR: MySQL full UI flow', () => {
  test.skip(!RUN_LIVE_CONNECTOR_E2E, 'Set RUN_CONNECTOR_E2E=1 after make test-db-up');

  test('connect → infer → import → synthesize → download', async ({ page, request }) => {
    test.setTimeout(180_000);
    const sourceName = `e2e-my-${Date.now()}`;
    try {
      await connectImportSynthesize(page, request, {
        tab: 'MySQL',
        creds: MY,
        connector: 'mysql',
        schema: MY.database,
        sourceName,
      });
    } finally {
      const list = await request.get(`${API}/datasources`);
      for (const s of await list.json()) {
        if (s.name === sourceName) await request.delete(`${API}/datasources/${s.id}`);
      }
    }
  });
});

test.describe('Pre-PR: Snowflake + SQLite regression (UI smoke)', () => {
  test('Snowflake tab renders form without regression', async ({ page }) => {
    await page.goto('/');
    await page.getByText('Connect Source', { exact: true }).click();
    await page.getByRole('button', { name: 'Snowflake', exact: true }).click();
    await expect(page.getByPlaceholder('myorg-myaccount')).toBeVisible();
    await expect(page.getByPlaceholder('COMPUTE_WH')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Test Connection' })).toBeDisabled();
  });

  test('SQLite test + browse still works', async ({ page }) => {
    await page.goto('/');
    await page.getByText('Connect Source', { exact: true }).click();
    await page.getByRole('button', { name: 'SQLite', exact: true }).click();
    await page.getByPlaceholder('/path/to/database.db').fill(SQLITE_DB);
    await page.getByRole('button', { name: 'Test Connection' }).click();
    await expect(page.getByText(/Connected — \d+ table\(s\) found/)).toBeVisible({ timeout: 15_000 });
    await page.getByRole('button', { name: 'Browse Tables →' }).click();
    await expect(page.getByText('users', { exact: true })).toBeVisible({ timeout: 10_000 });
  });
});
