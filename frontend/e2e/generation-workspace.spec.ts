import { expect, test, type APIRequestContext, type Page } from '@playwright/test';

const API = 'http://localhost:8000/api';
const SOURCE_PATH = '/Users/apackkildurai/workspace/chitral/data/marketing_seed.db';

type Dataset = { id: string; name: string };
type Relationship = { id: string; source_id: string; target_id: string };

async function canvas(request: APIRequestContext) {
  const datasets = (await (await request.get(`${API}/datasets?limit=500`)).json()).items as Dataset[];
  const relationships = await (await request.get(`${API}/relationships`)).json() as Relationship[];
  return { datasets, relationships };
}

async function source(request: APIRequestContext) {
  const existing = await (await request.get(`${API}/datasources`)).json() as { id: string; name: string }[];
  const found = existing.find((item) => item.name === 'e2e-marketing-source');
  if (found) return found.id;
  const response = await request.post(`${API}/datasources`, { data: {
    name: 'e2e-marketing-source', connector_type: 'sqlite',
    config: { connector_type: 'sqlite', db_path: SOURCE_PATH, database: 'main', schema_name: 'main' },
    database: 'main', schema_name: 'main', role: 'source',
  } });
  expect(response.status()).toBe(201);
  return (await response.json()).id as string;
}

async function createJourneyDraft(request: APIRequestContext, name: string, invalidCycle = false) {
  const state = await canvas(request);
  const byName = new Map(state.datasets.map((item) => [item.name, item]));
  const customers = byName.get('customers')!;
  const events = byName.get('ad_events')!;
  const conversions = byName.get('conversions')!;
  const selected = [customers, events, conversions];
  const selectedIds = new Set(selected.map((item) => item.id));
  const relationships = state.relationships.filter((item) => selectedIds.has(item.source_id) && selectedIds.has(item.target_id));
  const actor = (datasetId: string, timestamp: string, id: string, discriminator: string | null) => ({
    id, dataset_id: datasetId, name: id[0].toUpperCase() + id.slice(1),
    representation: discriminator ? 'discriminator' : 'table', timestamp_column: timestamp,
    actor: { entity_dataset_id: customers.id, entity_key_columns: ['customer_id'], event_key_columns: ['customer_id'] },
    correlation_columns: [],
    discriminator: discriminator ? { column: 'event_type', value: discriminator } : null,
    occurrence: { min_occurrences: 0, max_occurrences: 1 },
  });
  const transitions = [
    { id: 'impression-click', from_event_id: 'impression', to_event_id: 'click', probability: '0.6', selection: 'independent', group_id: null, delay_distribution: { distribution_type: 'uniform', min_ms: 100, max_ms: 5000 }, correlation_policy: { actor: 'inherit', columns: [] } },
    { id: 'click-conversion', from_event_id: 'click', to_event_id: 'conversion', probability: '0.25', selection: 'independent', group_id: null, delay_distribution: { distribution_type: 'uniform', min_ms: 1000, max_ms: 20000 }, correlation_policy: { actor: 'inherit', columns: [] } },
  ];
  if (invalidCycle) transitions.push({ id: 'conversion-impression', from_event_id: 'conversion', to_event_id: 'impression', probability: '0.1', selection: 'independent', group_id: null, delay_distribution: { distribution_type: 'constant', value_ms: 1 }, correlation_policy: { actor: 'inherit', columns: [] } });
  const specification = {
    schema_version: 1, name, mode: 'journey_scenario',
    profile_ref: { id: 'canvas', version: 'current' },
    datasets: selected.map((item, ordinal) => ({ dataset_id: item.id, table_name: item.name, output_rows: 1000, ordinal })),
    relationship_policy: { preserve: true, cycle_strategy: 'reject' },
    relationships: relationships.map((item) => ({ id: item.id, source_dataset_id: item.source_id, target_dataset_id: item.target_id })),
    event_definitions: [actor(events.id, 'event_ts', 'impression', 'impression'), actor(events.id, 'event_ts', 'click', 'click'), actor(conversions.id, 'conversion_ts', 'conversion', null)],
    temporal_constraints: [], transitions,
    outputs: [{ output_type: 'parquet', id: 'download', tables: selected.map((item) => ({ dataset_id: item.id, table_name: item.name })) }],
    seed_policy: { explicit_seed: 17 }, privacy_policy_ref: 'e2e-approved',
  };
  const response = await request.post(`${API}/generation-specs`, { data: { specification } });
  expect(response.status()).toBe(201);
  return response.json();
}

async function openDraft(page: Page, name: string) {
  await page.goto('/');
  await page.getByTestId('journey-workspace-button').click();
  await page.getByRole('button', { name }).click();
  await expect(page.getByLabel('Name', { exact: true })).toHaveValue(name);
}

test.describe.serial('Journey specification workspace', () => {
  test('1. relational-only specifications remain optional and existing synthesis remains available', async ({ page }) => {
    await page.goto('/');
    await page.getByTestId('journey-workspace-button').click();
    const name = `Relational ${Date.now()}`;
    await page.getByLabel('Specification name').fill(name);
    await page.getByRole('button', { name: 'Create draft' }).click();
    await expect(page.getByLabel('Mode')).toHaveValue('relational_snapshot');
    await page.getByRole('button', { name: 'Close journey specification' }).click();
    await expect(page.getByRole('button', { name: 'Synthesize' })).toBeVisible();
  });

  test('2. journey mapping validates, publishes, previews, executes, and exposes accepted output', async ({ page, request }) => {
    test.setTimeout(180_000);
    const name = `Campaign journey ${Date.now()}`;
    const draft = await createJourneyDraft(request, name);
    const sourceId = await source(request);
    await openDraft(page, name);
    await page.getByRole('button', { name: 'Validate', exact: true }).click();
    await expect(page.getByText('Server validated')).toBeVisible();
    const published = await request.post(`${API}/generation-specs/${draft.spec_id}/publish`, { data: { expected_revision: 1 } });
    expect(published.status(), await published.text()).toBe(201);
    await page.getByRole('button', { name: 'Close journey specification' }).click();
    await openDraft(page, name);
    await expect(page.getByText('Published preview')).toBeVisible();
    await page.getByRole('button', { name: 'Generate preview' }).click();
    await expect(page.getByText(/Quality accepted/)).toBeVisible({ timeout: 30_000 });
    await page.getByLabel('Execution source').selectOption(sourceId);
    await page.getByRole('button', { name: 'Start job' }).click();
    await expect(page.getByText('done', { exact: true })).toBeVisible({ timeout: 150_000 });
    await expect(page.getByText('Publication: accepted')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download accepted output' })).toBeVisible();
  });

  test('3. discriminator-table events render as one physical preview table', async ({ page, request }) => {
    const name = `Discriminator ${Date.now()}`;
    const draft = await createJourneyDraft(request, name);
    const published = await request.post(`${API}/generation-specs/${draft.spec_id}/publish`, { data: { expected_revision: 1 } });
    expect(published.status(), await published.text()).toBe(201);
    await openDraft(page, name);
    await expect(page.getByText('Published preview')).toBeVisible();
    await page.getByRole('button', { name: 'Generate preview' }).click();
    await expect(page.getByText(/ad_events · \d+ samples/)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole('dialog').getByRole('button', { name: 'journey', exact: true })).toBeVisible();
  });

  test('4. cyclic journey validation blocks publish with field-linked diagnostics', async ({ page, request }) => {
    const name = `Invalid cycle ${Date.now()}`;
    await createJourneyDraft(request, name, true);
    await openDraft(page, name);
    await page.getByRole('button', { name: 'Validate', exact: true }).click();
    await expect(page.getByRole('alert', { name: 'Validation errors' })).toBeVisible();
    await expect(page.getByText(/acyclic/i).first()).toBeVisible();
  });

  test('5. stale draft conflicts require explicit recovery and never overwrite', async ({ page, request }) => {
    const name = `Conflict ${Date.now()}`;
    const draft = await createJourneyDraft(request, name);
    await openDraft(page, name);
    const serverCopy = structuredClone(draft.specification);
    serverCopy.name = `${name} server`;
    const changed = await request.put(`${API}/generation-specs/${draft.spec_id}/draft`, { headers: { 'If-Match': draft.etag }, data: { expected_revision: 1, specification: serverCopy } });
    expect(changed.status()).toBe(200);
    await page.getByLabel('Name', { exact: true }).fill(`${name} local`);
    await expect(page.getByText('Conflict requires action')).toBeVisible({ timeout: 5000 });
    await expect(page.getByRole('button', { name: 'Reload server draft' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Keep edits as new draft' })).toBeVisible();
  });

  test('6. cancellation keeps a journey execution unpublished', async ({ request }) => {
    test.setTimeout(60_000);
    const name = `Cancellation ${Date.now()}`;
    const draft = await createJourneyDraft(request, name);
    const publish = await request.post(`${API}/generation-specs/${draft.spec_id}/publish`, { data: { expected_revision: 1 } });
    const sourceId = await source(request);
    const queued = await request.post(`${API}/generation-specs/${draft.spec_id}/versions/1/execute`, { data: { datasource_id: sourceId, output_id: 'download' } });
    expect(queued.status()).toBe(202);
    const jobId = (await queued.json()).job_id;
    await request.post(`${API}/synthetic/jobs/${jobId}/cancel`, { data: {} });
    await expect.poll(
      async () => (await (await request.get(`${API}/synthetic/jobs/${jobId}`)).json()).status,
      { timeout: 60_000 },
    ).toBe('cancelled');
    const status = await (await request.get(`${API}/synthetic/jobs/${jobId}`)).json();
    expect(status.publication_status).toBe('unpublished');
    expect(status.download_url).toBeNull();
    expect(publish.status()).toBe(201);
  });

  test('7. keyboard focus is trapped and restored for core mapping controls', async ({ page }) => {
    await page.goto('/');
    const opener = page.getByTestId('journey-workspace-button');
    await opener.focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('button', { name: 'Close journey specification' })).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    expect(await page.getByRole('dialog').evaluate((dialog) => dialog.contains(document.activeElement))).toBe(true);
    await page.keyboard.press('Escape');
    await expect(opener).toBeFocused();
  });
});
