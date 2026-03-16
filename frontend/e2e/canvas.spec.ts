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
    await expect(page.getByText(/result\(s\) found/)).toBeVisible();

    // Clear search
    await page.locator('button').filter({ has: page.locator('svg') }).locator('visible=true').last().click();
    await expect(page.getByText(/result\(s\) found/)).toBeHidden();
  });

  test('"Auto Layout" rearranges nodes without error', async ({ page }) => {
    const name = `dim_layout_${Date.now()}`;
    await createDataset(page, name);

    await page.getByText('Auto Layout').click();

    // Page should not crash – canvas and node still visible
    await expect(
      page.locator('.react-flow__node').filter({ hasText: name }),
    ).toBeVisible({ timeout: 5000 });
  });
});
