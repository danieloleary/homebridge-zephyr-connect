import { expect, test } from '@playwright/test';

// Common phone, tablet, desktop and wide screens, plus both sides of the CSS breakpoints.
const viewports = [
  [320, 568],
  [375, 667],
  [390, 844],
  [430, 932],
  [440, 800],
  [441, 800],
  [760, 900],
  [761, 900],
  [768, 1024],
  [844, 390],
  [1024, 768],
  [1280, 800],
  [1440, 900],
  [1920, 1080],
  [2560, 1440],
] as const;

for (const [width, height] of viewports) {
  test(`status panel ${width}x${height}`, async ({ page }, info) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => {
      if (message.type() === 'error' || message.type() === 'warning') errors.push(message.text());
    });
    await page.setViewportSize({ width, height });
    await page.goto('/');
    await expect(page).toHaveTitle(/Zephyr Connect/);
    await expect(page.getByText('Demo data')).toBeVisible();
    await expect(page.locator('#fan')).toHaveText('Level 2');
    await expect(page.locator('#light')).toHaveText('Level 1');
    await expect(page.locator('#grease')).toHaveText('82%');
    await expect(page.locator('#timer')).toHaveText('4m 00s');
    await expect(page.locator('#control')).toHaveText('Disabled');
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    );
    expect(hasOverflow).toBe(false);
    await expect(page.locator('#fan-bar')).toHaveCSS('width', /[1-9]/);
    await page.screenshot({
      path: info.outputPath('online.png'),
      fullPage: true,
      animations: 'disabled',
    });
    let stale = false;
    // An uncertain write may still leave readable state. Commands remain blocked.
    await page.route('**/api/status', async (route) => {
      const upstream = await route.fetch();
      const payload = await upstream.json();
      payload.result.available = !stale;
      payload.result.needs_read = true;
      if (stale) payload.result.snapshot.observed_at = new Date(Date.now() - 180000).toISOString();
      payload.result.error = 'Synthetic fault';
      await route.fulfill({ json: payload });
    });
    await page.getByRole('button', { name: 'Refresh status' }).click();
    await expect(page.locator('#control')).toHaveText('Fresh read required');
    await expect(page.locator('#fan')).toHaveText('Level 2');
    await expect(page.locator('#notice')).toBeVisible();
    await page.screenshot({
      path: info.outputPath('uncertain.png'),
      fullPage: true,
      animations: 'disabled',
    });
    stale = true;
    await page.getByRole('button', { name: 'Refresh status' }).click();
    await expect(page.locator('#status')).toHaveText('Unavailable');
    await expect(page.locator('#fan')).toHaveText('—');
    await expect(page.locator('#grease')).toHaveText('—');
    await expect(page.locator('#control')).toHaveText('Fresh read required');
    await expect(page.locator('#notice')).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth),
    ).toBe(false);
    await page.screenshot({
      path: info.outputPath('unavailable.png'),
      fullPage: true,
      animations: 'disabled',
    });
    await page.unroute('**/api/status');
    await page.getByRole('button', { name: 'Refresh status' }).click();
    await expect(page.locator('#fan')).toHaveText('Level 2');
    expect(errors).toEqual([]);
  });
}
