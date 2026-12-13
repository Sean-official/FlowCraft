// Experimental fixed offline fixture. No URL/HTML/evaluate/code input exists.
import { chromium } from '../frontend/node_modules/playwright/index.mjs';
import { createHash, randomUUID } from 'node:crypto';
import { readFile, open, realpath } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import readline from 'node:readline';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WIDTH = 1024, HEIGHT = 768;
const KEYS = new Set(['Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End']);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const FIXTURE = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
<style>*{box-sizing:border-box}body{font:18px Arial,sans-serif;margin:30px;background:#f7f9fd;color:#182230}h1{font-size:25px;margin:0 0 24px}label{display:block;margin:16px 0 8px}input,#editor{width:660px;padding:12px;border:2px solid #98a2b3;background:white;font:20px Arial,sans-serif}input{height:56px}button{margin:18px 0;padding:12px 24px;background:#175cd3;color:white;border:0;font-size:18px}#editor{height:110px;white-space:pre-wrap}canvas{display:block;margin-top:12px;border:2px solid #98a2b3;background:white;outline:none}#status{font-size:15px;margin-left:18px;color:#475467}</style></head>
<body><h1>FlowCraft · Offline background browser input fixture</h1>
<label for="input">Literal input · ASCII key events / Unicode insertText</label><input id="input" autocomplete="off" spellcheck="false" maxlength="2048">
<button id="button" type="button">Coordinate / Enter counter</button><span id="status">Button: 0</span>
<label>Contenteditable · multiline text</label><div id="editor" contenteditable="true" spellcheck="false"></div>
<label>Canvas · coordinate click and directional keys</label><canvas id="canvas" width="360" height="160" tabindex="0"></canvas>
<script>(()=>{'use strict';
 const names=['pointerdown','pointerup','click','keydown','keyup','keypress','beforeinput','input','button_clicks','canvas_clicks','canvas_keys','untrusted'];
 const counters=Object.fromEntries(names.map(k=>[k,0]));const elements=['input','button','editor','canvas'];
 const marker={x:24,y:24};const canvas=document.getElementById('canvas');const ctx=canvas.getContext('2d');
 function draw(){ctx.clearRect(0,0,360,160);ctx.fillStyle='#eff4ff';ctx.fillRect(0,0,360,160);ctx.fillStyle='#175cd3';ctx.beginPath();ctx.arc(marker.x,marker.y,8,0,Math.PI*2);ctx.fill();ctx.fillStyle='#182230';ctx.font='15px Arial';ctx.fillText('Page-local pointer and keys',15,145)}draw();
 for(const name of names.slice(0,8))document.addEventListener(name,e=>{if(elements.includes(e.target.id)){counters[name]++;if(!e.isTrusted)counters.untrusted++;}},true);
 document.getElementById('button').addEventListener('click',()=>{counters.button_clicks++;document.getElementById('status').textContent='Button: '+counters.button_clicks});
 canvas.addEventListener('click',e=>{const rect=canvas.getBoundingClientRect();marker.x=Math.max(8,Math.min(352,Math.round(e.clientX-rect.left)));marker.y=Math.max(8,Math.min(152,Math.round(e.clientY-rect.top)));counters.canvas_clicks++;draw()});
 canvas.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))return;e.preventDefault();counters.canvas_keys++;if(e.key==='ArrowLeft')marker.x-=5;if(e.key==='ArrowRight')marker.x+=5;if(e.key==='ArrowUp')marker.y-=5;if(e.key==='ArrowDown')marker.y+=5;marker.x=Math.max(8,Math.min(352,marker.x));marker.y=Math.max(8,Math.min(152,marker.y));draw()});
 function snapshot(){const active=document.activeElement;let selection=null;if(active.id==='input')selection=[active.selectionStart,active.selectionEnd];return{input:document.getElementById('input').value,editor:document.getElementById('editor').innerText.replace(/\\r/g,''),active:elements.includes(active.id)?active.id:'body',selection,counters:{...counters},canvas:{...marker}}}
 Object.defineProperty(window,'__flowcraftSnapshot',{value:snapshot,writable:false,configurable:false});
})();</script></body></html>`;

let browser, context, page, directory, frame, timer, closing;
let stopped = false, started = false, used = new Set(), sequence = Promise.resolve();
const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
function sha(raw) { return createHash('sha256').update(raw).digest('hex'); }
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map(k => [k, canonical(value[k])]));
  return value;
}
function same(a, b) { return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b)); }
function check() { if (stopped) throw new Error('Stopped'); }
function keys(value, expected) { if (Object.keys(value).sort().join(',') !== expected.sort().join(',')) throw new Error('InvalidRequest'); }
async function closeResources() {
  if (closing) return closing;
  if (!browser && !context) return true;
  closing = (async () => {
    let confirmed = true;
    try { if (context) await context.close(); } catch { confirmed = false; }
    try { if (browser) await browser.close(); } catch { confirmed = false; }
    return confirmed && (!browser || !browser.isConnected());
  })();
  return closing;
}
async function stop() { stopped = true; await closeResources(); }
async function snapshot() { return page.evaluate(() => window.__flowcraftSnapshot()); }
async function writeNew(file, raw) { const fd = await open(file, 'wx'); try { await fd.writeFile(raw); await fd.sync(); } finally { await fd.close(); } }

async function start(request) {
  keys(request, ['op', 'request_id', 'directory', 'timeout_ms']);
  if (started || typeof request.directory !== 'string' || !Number.isInteger(request.timeout_ms)
      || request.timeout_ms < 1 || request.timeout_ms > 120000) throw new Error('InvalidStart');
  started = true;
  directory = path.resolve(request.directory);
  const parent = path.dirname(directory);
  if (path.basename(directory) !== 'browser' || !UUID.test(path.basename(parent))
      || path.dirname(parent) !== path.join(ROOT, '.runtime', 'background-cu')
      || await realpath(directory) !== directory) throw new Error('InvalidDirectory');
  for (const child of ['actions', 'frames']) if (await realpath(path.join(directory, child)) !== path.join(directory, child)) throw new Error('InvalidDirectory');
  timer = setTimeout(() => void stop(), request.timeout_ms);
  browser = await chromium.launch({ channel: 'msedge', headless: true, chromiumSandbox: true,
    timeout: Math.min(5000, request.timeout_ms) });
  check();
  context = await browser.newContext({ javaScriptEnabled: true, serviceWorkers: 'block',
    acceptDownloads: false, viewport: { width: WIDTH, height: HEIGHT }, locale: 'zh-CN' });
  await context.route('**/*', async route => { await route.abort('blockedbyclient'); void stop(); });
  page = await context.newPage();
  context.on('page', other => { if (other !== page) { void other.close(); void stop(); } });
  page.on('popup', other => { void other.close(); void stop(); });
  page.on('download', download => { void download.cancel(); void stop(); });
  page.on('dialog', dialog => { void dialog.dismiss(); void stop(); });
  page.on('framenavigated', navigated => { if (navigated !== page.mainFrame() || navigated.url() !== 'about:blank') void stop(); });
  page.setDefaultTimeout(3000);
  await page.setContent(FIXTURE, { waitUntil: 'domcontentloaded' });
  check();
  return { version: browser.version(), fixture: 'offline-controls-v1' };
}

async function observe(request) {
  keys(request, ['op', 'request_id']); check();
  if (!page) throw new Error('NotStarted');
  const state = await snapshot();
  const boxes = {};
  for (const name of ['input', 'button', 'editor', 'canvas']) boxes[name] = await page.locator('#' + name).boundingBox();
  const raw = await page.screenshot({ type: 'png', fullPage: false, animations: 'disabled' });
  if (raw.length > 4194304) throw new Error('ScreenshotTooLarge');
  const frame_id = randomUUID(), sha256 = sha(raw);
  await writeNew(path.join(directory, 'frames', frame_id + '.png'), raw);
  frame = { frame_id, sha256, created: Date.now() };
  return { frame_id, sha256, boxes, state };
}

async function action(request) {
  const common = ['op', 'request_id', 'frame_id', 'frame_sha256', 'action_id'];
  let parameters;
  if (request.op === 'click') {
    keys(request, [...common, 'x', 'y']);
    if (![request.x, request.y].every(Number.isFinite) || request.x < 0 || request.x >= WIDTH || request.y < 0 || request.y >= HEIGHT) throw new Error('InvalidCoordinates');
    parameters = { x: request.x, y: request.y };
  } else if (request.op === 'type_text') {
    keys(request, [...common, 'text', 'mode']);
    if (typeof request.text !== 'string' || [...request.text].length < 1 || [...request.text].length > 128
        || Buffer.byteLength(request.text, 'utf8') > 1024 || /[\p{Cc}\p{Cf}\p{Cs}]/u.test(request.text)) throw new Error('InvalidText');
    const mode = /^[\x20-\x7e]+$/u.test(request.text) ? 'keys' : 'insert_text';
    if (request.mode !== mode) throw new Error('InvalidTextMode');
    parameters = { mode, text_sha256: sha(Buffer.from(request.text, 'utf8')), text_length: [...request.text].length };
  } else if (request.op === 'press_key') {
    keys(request, [...common, 'key']);
    if (!KEYS.has(request.key)) throw new Error('InvalidKey');
    parameters = { key: request.key };
  } else throw new Error('InvalidOperation');
  check();
  if (!UUID.test(request.action_id) || used.has(request.action_id) || !frame
      || frame.frame_id !== request.frame_id || frame.sha256 !== request.frame_sha256
      || Date.now() - frame.created >= 5000) throw new Error('StaleOrRepeatedAction');
  if (sha(await readFile(path.join(directory, 'frames', frame.frame_id + '.png'))) !== frame.sha256) throw new Error('ChangedFrame');
  const saved = JSON.parse(await readFile(path.join(directory, 'actions', request.action_id + '.json'), 'utf8'));
  const binding = { op: request.op, frame_id: frame.frame_id, frame_sha256: frame.sha256, parameters };
  if (saved.state !== 'IN_FLIGHT' || saved.action_id !== request.action_id || !same(saved.binding, binding)) throw new Error('UncommittedIntent');
  const before = await snapshot();
  if (request.op === 'type_text' && !['input', 'editor'].includes(before.active)) throw new Error('NoTextTarget');
  used.add(request.action_id); frame = null;
  // Only these page-scoped Playwright APIs deliver input. No OS input API exists.
  if (request.op === 'click') await page.mouse.click(request.x, request.y);
  else if (request.op === 'press_key') await page.keyboard.press(request.key);
  else if (request.mode === 'keys') await page.keyboard.type(request.text);
  else await page.keyboard.insertText(request.text);
  check();
  return { state: await snapshot() };
}

async function dispatch(request) {
  let result;
  try {
    if (!request || typeof request !== 'object' || !UUID.test(request.request_id)) throw new Error('InvalidRequest');
    let details;
    if (request.op === 'start') details = await start(request);
    else if (request.op === 'observe') details = await observe(request);
    else details = await action(request);
    result = { request_id: request.request_id, ok: true, ...details };
  } catch {
    result = { request_id: request?.request_id, ok: false, error_type: 'BrowserCUOperationFailed' };
  }
  process.stdout.write(JSON.stringify(result) + '\n');
}

input.on('line', line => {
  let request;
  try {
    if (Buffer.byteLength(line, 'utf8') > 16384) throw new Error();
    request = JSON.parse(line);
  } catch { void stop(); return; }
  if (request?.op === 'close') {
    stopped = true;
    void (async () => {
      const closed = await closeResources();
      await sequence;
      // A launch that completed after the initial stop still needs closing.
      const cleanup_confirmed = closed && await closeResources();
      if (timer) clearTimeout(timer);
      process.stdout.write(JSON.stringify({ request_id: request.request_id, ok: true, cleanup_confirmed }) + '\n');
      input.close(); process.exitCode = cleanup_confirmed ? 0 : 1;
    })();
  } else sequence = sequence.then(() => dispatch(request));
});
input.on('close', () => { if (!stopped) void stop(); });
process.on('SIGINT', () => void stop());
process.on('SIGTERM', () => void stop());
