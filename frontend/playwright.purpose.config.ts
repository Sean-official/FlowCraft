import {defineConfig} from '@playwright/test';

export default defineConfig({
  testDir: './purpose-tests', workers: 1, timeout: 45_000,
  use: {baseURL: 'http://127.0.0.1:8774', channel: 'msedge', headless: true, viewport: {width: 1440, height: 920}, trace: 'off'},
  webServer: {command: '..\\.venv\\Scripts\\python.exe -X utf8 ..\\tests\\serve_purpose_ui.py',
    url: 'http://127.0.0.1:8774/api/bootstrap', reuseExistingServer: false, timeout: 30_000},
  reporter: [['list']],
});
