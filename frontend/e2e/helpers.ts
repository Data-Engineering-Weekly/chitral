import { type Page, expect } from '@playwright/test';

/**
 * Create a dataset via the two-step modal.
 * Returns after the modal closes and the node is expected on canvas.
 */
export async function createDataset(
  page: Page,
  name: string,
  type: 'dimension' | 'fact' = 'dimension',
) {
  await page.getByText('+ Add Dataset').click();
  await expect(page.getByText('Create Dataset')).toBeVisible();

  // Step 1 – Basic Info
  await page.getByPlaceholder('e.g., dim_customers, fct_orders').fill(name);

  if (type === 'fact') {
    await page.getByText('Fact').click();
  }

  await page.getByRole('button', { name: /Next: Fields/i }).click();

  // Step 2 – Fields (default field "id / UUID" is already present)
  await page.getByRole('button', { name: /Create Dataset/i }).click();

  // Wait for modal to close
  await expect(page.getByText('Create Dataset').first()).toBeHidden({ timeout: 5000 });
}

/**
 * Open the context menu on a node by clicking its "..." trigger button.
 */
export async function openContextMenu(page: Page, nodeLabel: string) {
  const node = page.locator('.react-flow__node').filter({ hasText: nodeLabel });
  await expect(node).toBeVisible({ timeout: 5000 });
  // A long-lived E2E backend can accumulate enough datasets for a newly
  // created node to be outside the current React Flow viewport. Fit the graph
  // before interacting so repeated/stress runs exercise the menu behavior,
  // rather than timing out on an off-screen transformed element.
  const bounds = await node.boundingBox();
  const viewport = page.viewportSize();
  if (
    bounds &&
    viewport &&
    (bounds.x < 0 || bounds.y < 0 || bounds.x + bounds.width > viewport.width || bounds.y + bounds.height > viewport.height)
  ) {
    await page.locator('.react-flow__controls-fitview').click();
    await page.waitForTimeout(350);
  }
  // Hover first so the trigger is visible (MetricNode hides it until hover)
  await node.hover();
  await node.getByTestId('node-menu-trigger').click();
  // Wait for context menu to appear
  await expect(page.getByTestId('context-menu')).toBeVisible({ timeout: 3000 });
}

/**
 * Assert a react-hot-toast notification with the given text appears.
 * react-hot-toast renders inside a div[role="status"] or its container.
 */
export async function waitForToast(page: Page, text: string | RegExp) {
  const toast = page.locator('[role="status"], [data-testid="toast"]').filter({ hasText: text });
  await expect(toast.first()).toBeVisible({ timeout: 5000 });
}
