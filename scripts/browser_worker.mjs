// Closed helper: one local HTML table, no model-provided JavaScript/actions.
import { chromium } from '../frontend/node_modules/playwright/index.mjs';
import { createHash } from 'node:crypto';
import { open } from 'node:fs/promises';
import readline from 'node:readline';

let browser = null;
let context = null;
let cancelReason = null;
let started = false;
let blocked = 0;
let closing = null;
const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

async function closeResources() {
  if (closing) return closing;
  if (!context && !browser) return true;
  closing = (async () => {
    let closed = true;
    try { if (context) await context.close(); } catch { closed = false; }
    try { if (browser) await browser.close(); } catch { closed = false; }
    return closed && (!browser || !browser.isConnected());
  })();
  return closing;
}
async function cancel(reason) {
  cancelReason ??= reason;
  await closeResources();
}
function check() {
  if (cancelReason) throw new Error(cancelReason);
}
function category(value) {
  const text = value.trim();
  if (!text || [...text].length > 80 || /^[=+\-@]/u.test(text)
      || /[\p{Cc}\p{Cf}*?~]/u.test(text)) throw new Error('UnsupportedTable');
  return text;
}
function amount(value) {
  const text = value.trim();
  if (!/^[+-]?\d{1,7}(?:\.\d{1,2})?$/u.test(text)) throw new Error('UnsupportedAmount');
  const negative = text.startsWith('-');
  const [integer, decimal = ''] = text.replace(/^[+-]/u, '').split('.');
  let cents = BigInt(integer) * 100n + BigInt(decimal.padEnd(2, '0'));
  if (cents > 100000000n) throw new Error('UnsupportedAmount');
  if (negative) cents = -cents;
  const absolute = cents < 0 ? -cents : cents;
  return `${cents < 0 ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}`;
}
function csvCell(value) {
  return /[",\r\n]/u.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}
async function writeNew(path, raw) {
  const file = await open(path, 'wx');
  try { await file.writeFile(raw); } finally { await file.close(); }
}

async function run(request) {
  let timer;
  let result = { ok: false, cleanup_confirmed: false };
  try {
    if (!request || Object.keys(request).sort().join(',') !== 'html,output,screenshot,timeout_ms'
        || typeof request.html !== 'string' || Buffer.byteLength(request.html, 'utf8') > 32768
        || request.html.includes('\0') || typeof request.output !== 'string'
        || typeof request.screenshot !== 'string' || request.output === request.screenshot
        || !Number.isInteger(request.timeout_ms) || request.timeout_ms < 1 || request.timeout_ms > 120000)
      throw new Error('InvalidRequest');
    timer = setTimeout(() => void cancel('TimeoutError'), request.timeout_ms);
    browser = await chromium.launch({ channel: 'msedge', headless: true,
      timeout: Math.min(request.timeout_ms, 5000), chromiumSandbox: true });
    check();
    context = await browser.newContext({ javaScriptEnabled: false, serviceWorkers: 'block',
      acceptDownloads: false, viewport: { width: 1280, height: 800 }, locale: 'zh-CN' });
    await context.route('**/*', async route => { blocked++; await route.abort('blockedbyclient'); });
    const page = await context.newPage();
    page.on('framenavigated', frame => {
      if (frame === page.mainFrame() && frame.url() !== 'about:blank') void cancel('NavigationBlocked');
    });
    page.setDefaultTimeout(Math.min(request.timeout_ms, 5000));
    // Freeze local document policy before parsing untrusted markup. Page-route
    // interception additionally aborts all http(s) image requests allowed here.
    const policy = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data: http: https:; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";
    await page.setContent(`<meta http-equiv="Content-Security-Policy" content="${policy}">` + request.html,
      { waitUntil: 'domcontentloaded' });
    check();
    const tables = page.locator('table');
    if (await tables.count() !== 1) throw new Error('UnsupportedTable');
    const rows = tables.locator('tr');
    const count = await rows.count();
    if (count < 2 || count > 101) throw new Error('UnsupportedTable');
    const header = rows.nth(0).locator('th,td');
    if (await header.count() !== 2 || (await header.nth(0).innerText()).trim().toLowerCase() !== 'category'
        || (await header.nth(1).innerText()).trim().toLowerCase() !== 'amount') throw new Error('UnsupportedTable');
    const data = [];
    for (let index = 1; index < count; index++) {
      check();
      const cells = rows.nth(index).locator('th,td');
      if (await cells.count() !== 2) throw new Error('UnsupportedTable');
      data.push([category(await cells.nth(0).innerText()), amount(await cells.nth(1).innerText())]);
    }
    const csv = Buffer.from('category,amount\n' + data.map(row => row.map(csvCell).join(',')).join('\n') + '\n', 'utf8');
    if (csv.length > 65536) throw new Error('OutputTooLarge');
    check();
    const png = await page.screenshot({ type: 'png', fullPage: false, animations: 'disabled' });
    if (png.length > 4194304) throw new Error('PreviewTooLarge');
    check();
    // Both are owned new paths. Unknown partial effects are retained for review;
    // no caller file is overwritten or automatically replayed.
    await writeNew(request.output, csv);
    await writeNew(request.screenshot, png);
    result = { ok: true, rows: data.length, sha256: createHash('sha256').update(csv).digest('hex'),
      version: browser.version(), page_requests_blocked: blocked, cleanup_confirmed: false };
  } catch (error) {
    result = { ok: false, error_type: cancelReason || (error?.message === 'InvalidRequest' ? 'InvalidRequest' : 'BrowserOperationFailed'),
      cleanup_confirmed: false };
  } finally {
    if (timer) clearTimeout(timer);
    result.cleanup_confirmed = await closeResources();
    input.close();
    process.stdout.write(JSON.stringify(result) + '\n');
    process.exitCode = result.ok && result.cleanup_confirmed ? 0 : 1;
  }
}

input.on('line', line => {
  if (Buffer.byteLength(line, 'utf8') > 262144) { void cancel('InvalidRequest'); return; }
  let value;
  try { value = JSON.parse(line); } catch { void cancel('InvalidRequest'); return; }
  if (!started) { started = true; void run(value); }
  else if (value && Object.keys(value).length === 1 && value.cancel === true) void cancel('Cancelled');
  else void cancel('InvalidRequest');
});
process.on('SIGTERM', () => void cancel('Cancelled'));
process.on('SIGINT', () => void cancel('Cancelled'));
