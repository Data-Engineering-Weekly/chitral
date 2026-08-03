import { test, expect } from '@playwright/test';
import { createDataset } from './helpers';

test.describe('Canvas – Core Interactions', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/');
    await expect(page.getByText('SynthLayer')).toBeVisible({ timeout: 10_000 });
  });

  test('app loads with branding visible', async ({ page }) => {
    await expect(page.getByText('Schema Designer')).toBeVisible();
    await expect(page.getByText('+ Add Dataset')).toBeVisible();
    await expect(page.getByText('Auto Layout')).toBeVisible();
  });

  test('"Add Dataset" opens the creation modal', async ({ page }) => {
    await page.getByText('+ Add Dataset').click();
    await expect(page.getByText('Create Dataset')).toBeVisible();
    await expect(
      page.getByPlaceholder('e.g., dim_customers, fct_orders'),
    ).toBeVisible();

    // Close without saving
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(
      page.getByPlaceholder('e.g., dim_customers, fct_orders'),
    ).toBeHidden();
  });

  test('create a dimension dataset end-to-end', async ({ page }) => {
    const name = `dim_test_${Date.now()}`;
    await createDataset(page, name, 'dimension');

    // New node should appear on the canvas
    const node = page.locator('.react-flow__node').filter({ hasText: name });
    await expect(node).toBeVisible({ timeout: 5000 });
  });

  test('create a fact dataset end-to-end', async ({ page }) => {
    const name = `fct_test_${Date.now()}`;
    await createDataset(page, name, 'fact');

    const node = page.locator('.react-flow__node').filter({ hasText: name });
    await expect(node).toBeVisible({ timeout: 5000 });
  });

  test('search bar filters nodes by label', async ({ page }) => {
    // Create two datasets so we have something to filter
    const nameA = `dim_alpha_${Date.now()}`;
    const nameB = `dim_beta_${Date.now()}`;
    await createDataset(page, nameA);
    await createDataset(page, nameB);

    const searchInput = page.getByPlaceholder(
      'Search datasets and metrics...',
    );

    // Search for nameA
    await searchInput.fill(nameA);
    await page.waitForTimeout(500);

    // Results counter should show
    await expect(page.getByText(/visible result/)).toBeVisible();

    // Clear search
    await page.locator('button').filter({ has: page.locator('svg') }).locator('visible=true').last().click();
    await expect(page.getByText(/visible result/)).toBeHidden();
  });

  test('"Auto Layout" changes node positions', async ({ page }) => {
    const nameA = `dim_layout_a_${Date.now()}`;
    const nameB = `dim_layout_b_${Date.now()}`;
    await createDataset(page, nameA);
    await createDataset(page, nameB);

    const nodeA = page.locator('.react-flow__node').filter({ hasText: nameA });
    const nodeB = page.locator('.react-flow__node').filter({ hasText: nameB });
    await expect(nodeA).toBeVisible({ timeout: 5000 });
    await expect(nodeB).toBeVisible({ timeout: 5000 });

    const before = await Promise.all([
      nodeA.evaluate((el) => el.getAttribute('style') ?? ''),
      nodeB.evaluate((el) => el.getAttribute('style') ?? ''),
    ]);

    await page.getByText('Auto Layout').click();
    // ELK + fitView animation
    await page.waitForTimeout(1200);

    await expect(nodeA).toBeVisible();
    await expect(nodeB).toBeVisible();

    const after = await Promise.all([
      nodeA.evaluate((el) => el.getAttribute('style') ?? ''),
      nodeB.evaluate((el) => el.getAttribute('style') ?? ''),
    ]);

    // At least one node must move — proves controlled state accepted the layout.
    expect(
      after[0] !== before[0] || after[1] !== before[1],
      `Auto Layout did not change node styles.\nBefore: ${before}\nAfter: ${after}`,
    ).toBe(true);
  });
});
