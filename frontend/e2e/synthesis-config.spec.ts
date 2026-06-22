import { test, expect } from '@playwright/test';
import { createDataset, openContextMenu } from './helpers';

test.describe('Synthesis Config – ordering rules', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/');
    await expect(page.getByText('SynthLayer')).toBeVisible({ timeout: 10_000 });
  });

  test('add an ordering rule, save, reopen — persisted', async ({ page }) => {
    const name = `fct_orders_${Date.now()}`;
    await createDataset(page, name, 'fact');

    // Open Edit Metadata and add two orderable fields
    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    await expect(page.getByText('Edit Metadata').first()).toBeVisible();

    for (const field of ['created_at', 'shipped_at']) {
      await page.getByRole('button', { name: /Add Field/i }).click();
      const inputs = page.getByPlaceholder('Field name');
      await inputs.last().fill(field);
      const selects = page.locator('select').filter({ hasText: 'STRING' });
      await selects.last().selectOption('TIMESTAMP');
    }

    // Synthesis section: add the rule
    const section = page.getByTestId('synthesis-config-section');
    await expect(section).toBeVisible();
    await page.getByTestId('add-ordering-rule').click();
    await page.getByTestId('rule-lower-0').selectOption('created_at');
    await page.getByTestId('rule-higher-0').selectOption('shipped_at');

    await page.getByRole('button', { name: /Save Changes/i }).click();
    await expect(page.getByText(/updated successfully/i)).toBeVisible();

    // Reopen and assert persistence
    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    await expect(page.getByTestId('synthesis-config-section')).toBeVisible();
    await expect(page.getByTestId('rule-lower-0')).toHaveValue('created_at');
    await expect(page.getByTestId('rule-higher-0')).toHaveValue('shipped_at');
  });

  test('composite unique key group persists', async ({ page }) => {
    const name = `fct_events_${Date.now()}`;
    await createDataset(page, name, 'fact');

    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    await expect(page.getByText('Edit Metadata').first()).toBeVisible();

    for (const field of ['site_id', 'slot']) {
      await page.getByRole('button', { name: /Add Field/i }).click();
      await page.getByPlaceholder('Field name').last().fill(field);
      const selects = page.locator('select').filter({ hasText: 'STRING' });
      await selects.last().selectOption('INTEGER');
    }

    await page.getByTestId('add-composite-group').click();
    const group = page.getByTestId('composite-group-0');
    await group.locator('select').selectOption('site_id');
    await group.locator('select').selectOption('slot');
    await expect(group.getByText('site_id')).toBeVisible();
    await expect(group.getByText('slot')).toBeVisible();

    await page.getByRole('button', { name: /Save Changes/i }).click();
    await expect(page.getByText(/updated successfully/i)).toBeVisible();

    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    const reopened = page.getByTestId('composite-group-0');
    await expect(reopened.getByText('site_id')).toBeVisible();
    await expect(reopened.getByText('slot')).toBeVisible();
  });

  test('discriminator column persists', async ({ page }) => {
    const name = `fct_disc_${Date.now()}`;
    await createDataset(page, name, 'fact');

    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    await expect(page.getByText('Edit Metadata').first()).toBeVisible();

    await page.getByRole('button', { name: /Add Field/i }).click();
    await page.getByPlaceholder('Field name').last().fill('status');
    // 'status' stays STRING (default type)

    await page.getByTestId('discriminator-select').selectOption('status');
    await page.getByRole('button', { name: /Save Changes/i }).click();
    await expect(page.getByText(/updated successfully/i)).toBeVisible();

    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();
    await expect(page.getByTestId('discriminator-select')).toHaveValue('status');
  });

  test('same column twice shows inline error', async ({ page }) => {
    const name = `dim_rule_${Date.now()}`;
    await createDataset(page, name);

    await openContextMenu(page, name);
    await page.getByText('Edit Metadata').click();

    for (const field of ['low_amt', 'high_amt']) {
      await page.getByRole('button', { name: /Add Field/i }).click();
      await page.getByPlaceholder('Field name').last().fill(field);
      const selects = page.locator('select').filter({ hasText: 'STRING' });
      await selects.last().selectOption('FLOAT');
    }

    await page.getByTestId('add-ordering-rule').click();
    await page.getByTestId('rule-lower-0').selectOption('low_amt');
    await page.getByTestId('rule-higher-0').selectOption('low_amt');
    await expect(page.getByText('Rule columns must differ.')).toBeVisible();
  });
});
