import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './ui-test',
  workers: 1,
  fullyParallel: false,
  reporter: 'line',
  use: {
    baseURL: 'http://127.0.0.1:18765',
    browserName: 'chromium',
    headless: true,
    timezoneId: 'UTC',
    locale: 'en-US',
    deviceScaleFactor: 1,
    screenshot: 'only-on-failure',
  },
  webServer: {
    command: '.venv/bin/python -m zephyr_bridge dashboard --demo --port 18765',
    url: 'http://127.0.0.1:18765/',
    reuseExistingServer: false,
    timeout: 20_000,
  },
});
