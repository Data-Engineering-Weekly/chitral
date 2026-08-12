import { test, expect } from '@playwright/test';
import { createDataset, openContextMenu, waitForToast } from './helpers';

test.describe('Context Menu – Dataset Actions', () => {
  test('right-click opens the context menu', async ({ page }) => {
    const name = `dim_menu_${Date.now()}`;
    await page.goto('/');
    await expect(page.getByText('Chitral')).toBeVisible({ timeout: 10_000 });
    await createDataset(page, name);

    await openContextMenu(page, name);

    const menu = page.getByTestId('context-menu');
    await expect(menu.getByText('View Details')).toBeVisible();
    await expect(menu.getByText('Edit Metadata')).toBeVisible();
    await expect(menu.getByText('Delete')).toBeVisible();
    await expect(menu.getByText('Show Lineage')).toBeVisible();
  });

  test('"View Details" shows metadata and fields table', async ({ page }) => {
    const name = `dim_details_${Date.now()}`;
    await page.goto('/');
    await expect(page.getByText('Chitral')).toBeVisible({ timeout: 10_000 });
    await createDataset(page, name);

    await openContextMenu(page, name);
    await page.getByTestId('context-menu').getByText('View Details').click();

    await expect(page.getByText('Dataset Details')).toBeVisible({ timeout: 5000 });
    await expect(page.getByText('Metadata')).toBeVisible();
    await expect(page.getByText('Fields')).toBeVisible();

    await expect(page.getByRole('columnheader', { name: 'Name' })).toBeVisible();
    await expect(page.getByRole('columnheader', { name: 'Type' })).toBeVisible();

    await page.getByRole('button', { name: 'Close' }).click();
    await expect(page.getByText('Dataset Details')).toBeHidden();
  });

  test('"Edit Metadata" updates dataset name', async ({ page }) => {
    const name = `dim_edit_${Date.now()}`;
    await page.goto('/');
    await expect(page.getByText('Chitral')).toBeVisible({ timeout: 10_000 });
    await createDataset(page, name);

    await openContextMenu(page, name);
    await page.getByTestId('context-menu').getByText('Edit Metadata').click();

    await expect(page.getByRole('heading', { name: 'Edit Metadata' })).toBeVisible({ timeout: 5000 });

    const nameInput = page.locator('input[placeholder="Dataset name"]');
    await expect(nameInput).toBeVisible();

    const updatedName = `${name}_updated`;
    await nameInput.clear();
    await nameInput.fill(updatedName);

    await page.getByRole('button', { name: /Save Changes/i }).click();

    await waitForToast(page, /updated successfully/i);
  });

  test('"Delete" removes the node after confirmation', async ({ page }) => {
    const name = `dim_del_${Date.now()}`;
    await page.goto('/');
    await expect(page.getByText('Chitral')).toBeVisible({ timeout: 10_000 });
    await createDataset(page, name);

    await openContextMenu(page, name);
    // "Delete" is the last item in a long menu and may overflow the viewport
    const menu = page.getByTestId('context-menu');
    const menuBox = await menu.boundingBox();
    const viewport = page.viewportSize();
    expect(menuBox).not.toBeNull();
    expect(viewport).not.toBeNull();
    expect(menuBox!.y).toBeGreaterThanOrEqual(0);
    expect(menuBox!.y + menuBox!.height).toBeLessThanOrEqual(viewport!.height);
    const deleteAction = page.getByTestId('context-menu').getByText('Delete');
    await deleteAction.click();

    await expect(page.getByText('This action cannot be undone')).toBeVisible({ timeout: 3000 });

    const confirmInput = page.getByPlaceholder(`Type "${name}" to confirm`);
    await confirmInput.fill(name);

    await page.getByRole('button', { name: /Delete Permanently/i }).click();

    // Node should be removed from canvas
    await expect(
      page.locator('.react-flow__node').filter({ hasText: name }),
    ).toBeHidden({ timeout: 10_000 });
  });
});
