import { test, expect, type Page } from '@playwright/test';
import { createDataset } from './helpers';

/**
 * Create two datasets and auto-layout so they don't overlap,
 * then return locators for both nodes.
 */
async function createTwoDatasets(page: Page, nameA: string, nameB: string) {
  await createDataset(page, nameA, 'dimension');
  await createDataset(page, nameB, 'fact');

  // Auto Layout to separate the nodes so handles don't overlap
  await page.getByText('Auto Layout').click();
  await page.waitForTimeout(500);

  const nodeA = page.locator('.react-flow__node').filter({ hasText: nameA });
  const nodeB = page.locator('.react-flow__node').filter({ hasText: nameB });
  await expect(nodeA).toBeVisible({ timeout: 5000 });
  await expect(nodeB).toBeVisible({ timeout: 5000 });

  return { nodeA, nodeB };
}

/**
 * Trigger a connection between two nodes using the dev-mode
 * __testTriggerConnect helper exposed on window by App.tsx.
 *
 * Physical click-to-connect is unreliable because the handles are only
 * 4 px wide and partially covered by column row divs.
 */
async function dragEdge(page: Page, nodeA: ReturnType<typeof page.locator>, nodeB: ReturnType<typeof page.locator>) {
  const sourceId = await nodeA.getAttribute('data-id');
  const targetId = await nodeB.getAttribute('data-id');
  if (!sourceId || !targetId) throw new Error('Could not read data-id from node elements');

  await page.evaluate(({ s, t }) => {
    const trigger = (window as unknown as Record<string, (s: string, t: string) => void>).__testTriggerConnect;
    if (!trigger) throw new Error('__testTriggerConnect not found — is the app running in dev mode?');
    trigger(s, t);
  }, { s: sourceId, t: targetId });
}

test.describe('Relationship Dialog', () => {
  test.beforeEach(async ({ page }) => {
    // Return an empty canvas so leftover nodes from prior runs don't
    // crowd the viewport and shrink handles to sub-pixel sizes.
    await page.route('**/spec', async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ nodes: [], edges: [] }),
        });
      } else {
        await route.continue();
      }
    });

    await page.goto('/');
    await expect(page.getByText('SynthLayer')).toBeVisible({ timeout: 10_000 });
  });

  test('drawing an edge between nodes opens the relationship dialog', async ({ page }) => {
    const nameA = `parent_${Date.now()}`;
    const nameB = `child_${Date.now()}`;
    const { nodeA, nodeB } = await createTwoDatasets(page, nameA, nameB);

    await dragEdge(page, nodeA, nodeB);

    await expect(page.getByText('Configure Relationship')).toBeVisible({ timeout: 5000 });
    await expect(page.getByText('Define join columns and constraints between tables')).toBeVisible();

    // Clean up — close dialog
    await page.getByRole('button', { name: 'Cancel' }).click();
  });

  test('cancelling the dialog does not create an edge', async ({ page }) => {
    const nameA = `no_edge_a_${Date.now()}`;
    const nameB = `no_edge_b_${Date.now()}`;
    const { nodeA, nodeB } = await createTwoDatasets(page, nameA, nameB);

    await dragEdge(page, nodeA, nodeB);
    await expect(page.getByText('Configure Relationship')).toBeVisible({ timeout: 5000 });

    const edgesBefore = await page.locator('.react-flow__edge').count();

    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByText('Configure Relationship')).toBeHidden();

    await expect(page.locator('.react-flow__edge')).toHaveCount(edgesBefore);
  });

  test('selecting columns and confirming creates an edge', async ({ page }) => {
    const nameA = `with_edge_a_${Date.now()}`;
    const nameB = `with_edge_b_${Date.now()}`;
    const { nodeA, nodeB } = await createTwoDatasets(page, nameA, nameB);

    const edgesBefore = await page.locator('.react-flow__edge').count();

    await dragEdge(page, nodeA, nodeB);
    await expect(page.getByText('Configure Relationship')).toBeVisible({ timeout: 5000 });

    // selects: [0] = relationship type, [1] = source col, [2] = target col, [3] = role
    const selects = page.locator('select');
    await selects.nth(1).selectOption({ value: 'id' });
    await selects.nth(2).selectOption({ value: 'id' });

    await page.getByRole('button', { name: 'Create Relationship' }).click();
    await expect(page.getByText('Configure Relationship')).toBeHidden();

    await expect(page.locator('.react-flow__edge')).toHaveCount(edgesBefore + 1, { timeout: 5000 });
  });

  test('dialog shows both table names and disables confirm until columns selected', async ({ page }) => {
    const nameA = `tbl_alpha_${Date.now()}`;
    const nameB = `tbl_beta_${Date.now()}`;
    const { nodeA, nodeB } = await createTwoDatasets(page, nameA, nameB);

    await dragEdge(page, nodeA, nodeB);
    await expect(page.getByText('Configure Relationship')).toBeVisible({ timeout: 5000 });

    // Both table names should appear in the dialog (scoped to avoid strict-mode violations
    // from the same name appearing in the canvas node, dialog header, and label)
    const dialog = page.locator('.fixed.inset-0');
    await expect(dialog.getByText(nameA).first()).toBeVisible();
    await expect(dialog.getByText(nameB).first()).toBeVisible();

    // "Create Relationship" should be disabled until columns are selected
    const confirmBtn = page.getByRole('button', { name: 'Create Relationship' });
    await expect(confirmBtn).toBeDisabled();

    await page.getByRole('button', { name: 'Cancel' }).click();
  });
});
