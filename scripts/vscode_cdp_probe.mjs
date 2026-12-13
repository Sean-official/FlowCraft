// Closed experimental renderer input. No Runtime/JavaScript/Monaco commands.
import { createHash, randomUUID } from 'node:crypto';
import { readFile, open, rename, mkdir, realpath, lstat } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const METHODS = new Set(['DOM.getDocument', 'DOM.querySelector', 'DOM.getBoxModel', 'DOM.getOuterHTML',
  'Accessibility.getFullAXTree', 'Page.captureScreenshot', 'Input.dispatchMouseEvent', 'Input.dispatchKeyEvent', 'Input.insertText']);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ASCII = 'flowcraft vscode 123';
const EDITED = 'flowcraft vscode 12';
const UNICODE = ' 中文🙂';
export const EXPECTED = EDITED + UNICODE;
const PNG = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const sha = raw => createHash('sha256').update(raw).digest('hex');
const ownerAlive = pid => { try { process.kill(pid, 0); return true; } catch { return false; } };
const CONTROL_ERRORS = new Set(['Cancelled', 'OwnerChanged', 'OwnerUnconfirmed', 'OwnerStopped', 'ControlUnavailable', 'DeadlineExceeded']);

class ProbeError extends Error {
  constructor(code) { super(code); this.code = code; }
}
function fail(code) { throw new ProbeError(code); }
function canonicalKeys(value, keys) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).sort().join(',') !== keys.sort().join(',')) fail('InvalidRequest');
}
async function notLink(file) {
  const info = await lstat(file);
  if (info.isSymbolicLink() || await realpath(file) !== file) fail('UnsafePath');
  return info;
}

async function controlJson(file) {
  // Only read retries across an atomic-replace sharing race. Never repeat input.
  const until = performance.now() + 250;
  while (true) {
    try {
      const info = await lstat(file);
      if (!info.isFile() || info.isSymbolicLink() || info.size > 65536) fail('ControlUnavailable');
      const raw = await readFile(file);
      if (raw.length > 65536) fail('ControlUnavailable');
      return { value: JSON.parse(raw.toString('utf8')), sha256: sha(raw) };
    } catch (error) {
      if (['EACCES', 'EPERM', 'EBUSY', 'ENOENT'].includes(error.code) && performance.now() < until) { await pause(5); continue; }
      if (error instanceof ProbeError) throw error;
      fail('ControlUnavailable');
    }
  }
}

export async function createControlGuard(request, { now = Date.now, isAlive = ownerAlive } = {}) {
  const source = path.join(request.directory, 'request.json');
  const initial = await controlJson(source), metadata = initial.value;
  const owner = metadata?.owner;
  if (!owner || !Number.isInteger(owner.pid) || owner.pid <= 0 || !Number.isFinite(owner.created) || owner.created <= 0
      || metadata.document !== request.file || metadata.method !== 'cdp'
      || typeof metadata.desktop !== 'string' || !/^FlowCraft-[0-9a-f]{32}$/.test(metadata.desktop)) fail('ControlUnavailable');
  const frozenOwner = { pid: owner.pid, created: owner.created };
  async function stopped() {
    try { await lstat(path.join(request.directory, 'stop.flag')); fail('Cancelled'); }
    catch (error) { if (error instanceof ProbeError) throw error; if (error.code !== 'ENOENT') fail('ControlUnavailable'); }
  }
  const check = async () => {
    await stopped();
    const current = await controlJson(source);
    if (current.sha256 !== initial.sha256 || current.value?.owner?.pid !== frozenOwner.pid
        || current.value?.owner?.created !== frozenOwner.created) fail('OwnerChanged');
    const heartbeat = (await controlJson(path.join(request.directory, 'owner-heartbeat.json'))).value;
    if (!heartbeat || heartbeat.pid !== frozenOwner.pid || heartbeat.created !== frozenOwner.created
        || !Number.isFinite(heartbeat.checked_ms) || now() - heartbeat.checked_ms > 2000
        || heartbeat.checked_ms - now() > 1000) fail('OwnerUnconfirmed');
    if (!isAlive(frozenOwner.pid)) fail('OwnerStopped');
    await stopped();
  };
  await check();
  check.owner = Object.freeze(frozenOwner);
  return check;
}

export async function validateRequest(request) {
  canonicalKeys(request, ['endpoint', 'directory', 'file', 'token']);
  if (typeof request.endpoint !== 'string' || typeof request.directory !== 'string'
      || typeof request.file !== 'string' || typeof request.token !== 'string' || !UUID.test(request.token)) fail('InvalidRequest');
  let endpoint;
  try { endpoint = new URL(request.endpoint); } catch { fail('InvalidEndpoint'); }
  if (endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1' || !endpoint.port
      || Number(endpoint.port) < 1024 || Number(endpoint.port) > 65535 || endpoint.username || endpoint.password
      || endpoint.search || endpoint.hash || endpoint.pathname !== '/') fail('InvalidEndpoint');
  const directory = path.resolve(request.directory), file = path.resolve(request.file);
  if (directory !== request.directory || file !== request.file || !UUID.test(path.basename(directory))
      || path.dirname(directory) !== path.join(ROOT, '.runtime', 'vscode-cu')
      || file !== path.join(directory, 'workspace', `FlowCraft-VSCode-${request.token}.txt`)) fail('UnsafePath');
  for (let item = directory; ; item = path.dirname(item)) {
    await notLink(item);
    if (item === ROOT) break;
    if (item === path.dirname(item)) fail('UnsafePath');
  }
  await notLink(path.dirname(file));
  const info = await notLink(file);
  if (!info.isFile() || info.nlink !== 1 || info.size !== 0) fail('InitialFileNotEmpty');
  return { ...request, endpoint: endpoint.origin, directory, file };
}

export function selectTarget(targets, request) {
  if (!Array.isArray(targets) || targets.length > 64) fail('TargetMismatch');
  const matches = targets.filter(target => target && target.type === 'page'
    && typeof target.title === 'string' && target.title.includes(request.token)
    && typeof target.url === 'string' && target.url.startsWith('vscode-file:') && target.url.includes('workbench'));
  if (matches.length !== 1) fail('TargetMismatch');
  const target = matches[0];
  if (typeof target.id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(target.id)
      || typeof target.webSocketDebuggerUrl !== 'string') fail('TargetMismatch');
  let socket;
  try { socket = new URL(target.webSocketDebuggerUrl); } catch { fail('TargetMismatch'); }
  const base = new URL(request.endpoint);
  if (socket.protocol !== 'ws:' || socket.hostname !== '127.0.0.1' || socket.port !== base.port
      || socket.username || socket.password || socket.search || socket.hash
      || socket.pathname !== '/devtools/page/' + target.id) fail('TargetMismatch');
  return target;
}

class CDP {
  constructor(socket, deadline, checkControl) {
    this.socket = socket; this.deadline = deadline; this.checkControl = checkControl; this.next = 1; this.pending = new Map();
    socket.addEventListener('message', event => {
      try {
        if (typeof event.data !== 'string' || Buffer.byteLength(event.data) > 16 * 1024 * 1024) fail('CDPProtocol');
        const value = JSON.parse(event.data);
        if (!Number.isInteger(value.id)) return; // No event bodies are persisted.
        const call = this.pending.get(value.id);
        if (!call) return;
        this.pending.delete(value.id); clearTimeout(call.timer);
        if (value.error) call.reject(new ProbeError('CDPProtocol'));
        else call.resolve(value.result || {});
      } catch { this.rejectAll(); }
    });
    socket.addEventListener('close', () => this.rejectAll());
    socket.addEventListener('error', () => this.rejectAll());
  }
  rejectAll() {
    for (const call of this.pending.values()) { clearTimeout(call.timer); call.reject(new ProbeError('CDPConnection')); }
    this.pending.clear();
  }
  async call(method, params = {}) {
    if (!METHODS.has(method)) fail('ForbiddenCDPMethod');
    await this.checkControl();
    if (Date.now() >= this.deadline) fail('DeadlineExceeded');
    const id = this.next++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new ProbeError('CDPTimeout')); },
        Math.min(5000, Math.max(1, this.deadline - Date.now())));
      this.pending.set(id, { resolve, reject, timer });
      try { this.socket.send(JSON.stringify({ id, method, params })); }
      catch { clearTimeout(timer); this.pending.delete(id); reject(new ProbeError('CDPConnection')); }
    });
  }
  async close() {
    this.rejectAll();
    if (this.socket.readyState === 3) return true;
    return new Promise(resolve => {
      const timer = setTimeout(() => resolve(false), 1500);
      this.socket.addEventListener('close', () => { clearTimeout(timer); resolve(true); }, { once: true });
      try { this.socket.close(); } catch { clearTimeout(timer); resolve(false); }
    });
  }
}

async function connect(url, WebSocketClass, deadline, checkControl) {
  await checkControl();
  const socket = new WebSocketClass(url);
  const client = new CDP(socket, deadline, checkControl);
  try { await new Promise((resolve, reject) => {
    const timer = setTimeout(() => { try { socket.close(); } catch {} reject(new ProbeError('CDPConnection')); }, 4000);
    socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
    socket.addEventListener('error', () => { clearTimeout(timer); reject(new ProbeError('CDPConnection')); }, { once: true });
    socket.addEventListener('close', () => { clearTimeout(timer); reject(new ProbeError('CDPConnection')); }, { once: true });
  }); } catch {
    const error = new ProbeError('CDPConnection'); error.ws_closed = await client.close(); throw error;
  }
  return client;
}

async function writeNew(file, raw) {
  const stream = await open(file, 'wx');
  try { await stream.writeFile(raw); await stream.sync(); } finally { await stream.close(); }
}
async function writeRecord(file, value, first = false) {
  const raw = Buffer.from(JSON.stringify(value, null, 2), 'utf8');
  if (first) return writeNew(file, raw);
  const temporary = file + '.' + randomUUID() + '.tmp';
  await writeNew(temporary, raw); await rename(temporary, file);
}
function decodeText(html) {
  return html.replace(/<[^>]*>/g, '').replace(/&#(?:x([0-9a-f]+)|([0-9]+));/gi, (_, hex, decimal) => {
    const point = parseInt(hex || decimal, hex ? 16 : 10);
    if (point > 0x10ffff || point >= 0xd800 && point <= 0xdfff) fail('ObservationFailed');
    return String.fromCodePoint(point);
  }).replace(/&(nbsp|lt|gt|quot|apos|amp);/g, (_, name) => ({ nbsp: ' ', lt: '<', gt: '>', quot: '"', apos: "'", amp: '&' })[name])
    .replace(/\u00a0/g, ' ').trimEnd();
}
function box(model) {
  const points = model?.content;
  if (!Array.isArray(points) || points.length !== 8 || !points.every(Number.isFinite)) fail('ObservationFailed');
  const xs = points.filter((_, i) => i % 2 === 0), ys = points.filter((_, i) => i % 2 === 1);
  const value = { x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) };
  if (value.x < 0 || value.y < 0 || value.width < 20 || value.height < 10
      || value.x + value.width > 8192 || value.y + value.height > 8192) fail('ObservationFailed');
  return value;
}
function pngInfo(raw) {
  if (raw.length < 45 || raw.length > 4 * 1024 * 1024 || !raw.subarray(0, 8).equals(PNG)
      || raw.toString('ascii', 12, 16) !== 'IHDR' || raw.toString('ascii', raw.length - 8, raw.length - 4) !== 'IEND') fail('InvalidScreenshot');
  const width = raw.readUInt32BE(16), height = raw.readUInt32BE(20);
  if (!width || !height || width > 8192 || height > 8192 || width * height > 16_000_000) fail('InvalidScreenshot');
  return { width, height };
}

export async function runProbe(rawRequest, { fetchImpl = fetch, WebSocketClass = WebSocket, controlNow = Date.now, isOwnerAlive = ownerAlive } = {}) {
  let request, evidence, cdp, activeIntent, activeJournal;
  let checkControl;
  let ownedEvidence = false;
  const actions = [], frames = [];
  const deadline = Date.now() + 45000;
  let targetId, socketUrl, savedBefore = false, dirtyBefore = false;
  async function target() {
    await checkControl();
    let response;
    try { response = await fetchImpl(request.endpoint + '/json/list', { redirect: 'error', signal: AbortSignal.timeout(2000) }); }
    catch { fail('CDPConnection'); }
    if (!response.ok) fail('CDPConnection');
    const raw = await response.text();
    if (Buffer.byteLength(raw) > 1024 * 1024) fail('TargetMismatch');
    let targets;
    try { targets = JSON.parse(raw); } catch { fail('TargetMismatch'); }
    const selected = selectTarget(targets, request);
    if (targetId && (selected.id !== targetId || selected.webSocketDebuggerUrl !== socketUrl)) fail('TargetChanged');
    return selected;
  }
  async function query(root, selector) { return (await cdp.call('DOM.querySelector', { nodeId: root, selector })).nodeId || 0; }
  async function state() {
    await target();
    const document = await cdp.call('DOM.getDocument', { depth: 0, pierce: false });
    const root = document.root?.nodeId;
    if (!Number.isInteger(root)) fail('ObservationFailed');
    const lines = await query(root, '.monaco-editor .view-lines');
    const surface = await query(root, '.monaco-editor .overflow-guard');
    if (!lines || !surface) fail('ObservationFailed');
    const html = (await cdp.call('DOM.getOuterHTML', { nodeId: lines })).outerHTML;
    if (typeof html !== 'string' || Buffer.byteLength(html) > 256 * 1024) fail('ObservationFailed');
    const text = decodeText(html);
    if (Buffer.byteLength(text) > 8192) fail('ObservationFailed');
    const rectangle = box((await cdp.call('DOM.getBoxModel', { nodeId: lines })).model);
    const focused = !!await query(root, '.monaco-editor.focused');
    const dirty = !!await query(root, '.tabs-container .tab.active.dirty');
    const ax = await cdp.call('Accessibility.getFullAXTree', {});
    if (!Array.isArray(ax.nodes) || ax.nodes.length > 20000) fail('ObservationFailed');
    const accessible = ax.nodes.filter(node => node && !node.ignored
      && ['textbox', 'textField'].includes(node.role?.value) && typeof node.value?.value === 'string');
    const matchingAx = accessible.filter(node => node.value.value.replace(/\r/g, '').trimEnd() === text);
    return { text, focused, dirty, rectangle, ax_text_matched: matchingAx.length > 0,
      ax_text_candidates: accessible.length, ax_nodes: ax.nodes.length };
  }
  async function waitFor(predicate, code) {
    const until = Math.min(deadline, Date.now() + 10000);
    let observation;
    while (Date.now() < until) {
      try { observation = await state(); if (await predicate(observation)) return observation; }
      catch (error) { if (error instanceof ProbeError && (CONTROL_ERRORS.has(error.code)
        || ['TargetChanged', 'TargetMismatch', 'CDPConnection'].includes(error.code))) throw error; }
      await pause(80); // Read-only observation retries; never repeat an input.
    }
    fail(code);
  }
  async function capture(stage, observation) {
    const value = await cdp.call('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
    if (typeof value.data !== 'string' || value.data.length > 6 * 1024 * 1024 || !/^[A-Za-z0-9+/]*={0,2}$/.test(value.data)) fail('InvalidScreenshot');
    const raw = Buffer.from(value.data, 'base64'), dimensions = pngInfo(raw), frame_id = randomUUID();
    const file = path.join(evidence, stage + '-' + frame_id + '.png');
    await writeNew(file, raw);
    const frame = { frame_id, path: file, sha256: sha(raw), stage, ...dimensions, editor_box: observation.rectangle,
      coordinate_space: 'CDP viewport CSS pixels; PNG may use device pixels', captured_ms: Date.now(),
      text_sha256: sha(Buffer.from(observation.text, 'utf8')), dirty: observation.dirty, focused: observation.focused,
      ax_text_matched: observation.ax_text_matched, ax_text_candidates: observation.ax_text_candidates };
    await writeRecord(file + '.json', frame, true); frames.push(frame);
    return frame;
  }
  async function key(key, code, vk, modifiers = 0) {
    const params = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers };
    await cdp.call('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...params });
    await cdp.call('Input.dispatchKeyEvent', { type: 'keyUp', ...params });
  }
  async function action(name, expectedBefore, operation, predicate, metadata = {}) {
    await checkControl();
    if (activeIntent) fail('UnknownAction');
    const before = await waitFor(value => value.text === expectedBefore, 'InputVerification');
    const frame = await capture('before-' + name, before);
    if (Date.now() - frame.captured_ms > 5000 || sha(await readFile(frame.path)) !== frame.sha256) fail('ChangedFrame');
    await target();
    const action_id = randomUUID();
    activeJournal = path.join(evidence, action_id + '.action.json');
    activeIntent = { state: 'IN_FLIGHT', action_id, name, frame_id: frame.frame_id, frame_sha256: frame.sha256,
      renderer_id: targetId, owner: checkControl.owner,
      expected_before_sha256: sha(Buffer.from(expectedBefore, 'utf8')), ...metadata };
    await writeRecord(activeJournal, activeIntent, true); // fsync completes before the first Input command.
    if (Date.now() - frame.captured_ms > 5000) fail('ChangedFrame');
    await checkControl();
    await operation(before);
    const after = await waitFor(predicate, name === 'save_ctrl_s' ? 'DiskVerification' : 'InputVerification');
    const nextFrame = await capture('after-' + name, after);
    const result = { ...activeIntent, state: 'VERIFIED', after_frame_id: nextFrame.frame_id,
      actual_text_sha256: sha(Buffer.from(after.text, 'utf8')), dirty_after: after.dirty,
      ax_text_matched: after.ax_text_matched };
    await writeRecord(activeJournal, result);
    actions.push(result); activeIntent = activeJournal = null;
    return after;
  }
  try {
    request = await validateRequest(rawRequest);
    checkControl = await createControlGuard(request, { now: controlNow, isAlive: isOwnerAlive });
    evidence = path.join(request.directory, 'cdp');
    try { await mkdir(evidence); } catch { fail('EvidenceExists'); }
    ownedEvidence = true;
    await writeRecord(path.join(evidence, 'session.json'), { state: 'STARTING', method: 'owned_renderer_raw_cdp' }, true);
    const selected = await target(); targetId = selected.id; socketUrl = selected.webSocketDebuggerUrl;
    cdp = await connect(socketUrl, WebSocketClass, deadline, checkControl);
    const initial = await waitFor(value => value.text === '' && !value.dirty, 'InitialEditorNotEmpty');
    await capture('before', initial);
    await action('editor_coordinate_click', '', async before => {
      const x = before.rectangle.x + Math.min(8, before.rectangle.width / 2);
      const y = before.rectangle.y + Math.min(8, before.rectangle.height / 2);
      await cdp.call('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 });
      await cdp.call('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1 });
    }, value => value.focused && value.text === '', { input_method: 'CDP page-local mouse' });
    await action('ascii_key_events', '', async () => {
      for (const character of ASCII) {
        const vk = character === ' ' ? 32 : character.toUpperCase().charCodeAt(0);
        const code = character === ' ' ? 'Space' : /[0-9]/.test(character) ? 'Digit' + character : 'Key' + character.toUpperCase();
        const params = { key: character, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: 0 };
        await cdp.call('Input.dispatchKeyEvent', { type: 'keyDown', text: character, unmodifiedText: character, ...params });
        await cdp.call('Input.dispatchKeyEvent', { type: 'keyUp', ...params });
      }
    }, value => value.text === ASCII && value.dirty, { input_method: 'CDP ASCII keyDown/text/keyUp', characters: ASCII.length });
    await action('arrow_left_delete', ASCII, async () => {
      await key('ArrowLeft', 'ArrowLeft', 37); await key('Delete', 'Delete', 46);
    }, value => value.text === EDITED && value.dirty, { input_method: 'CDP finite navigation keys', keys: ['ArrowLeft', 'Delete'] });
    await action('end_unicode_insert', EDITED, async () => {
      await key('End', 'End', 35);
      await cdp.call('Input.insertText', { text: UNICODE });
    }, value => value.text === EXPECTED && value.dirty, { input_method: 'CDP End + insertText; not OS IME', characters: [...UNICODE].length });
    const beforeSave = await state();
    dirtyBefore = beforeSave.dirty;
    savedBefore = (await readFile(request.file)).length === 0;
    if (!dirtyBefore || !savedBefore || beforeSave.text !== EXPECTED) fail('UnexpectedSaveBeforeShortcut');
    await action('save_ctrl_s', EXPECTED, async () => {
      await cdp.call('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Control', code: 'ControlLeft', windowsVirtualKeyCode: 17, nativeVirtualKeyCode: 17, modifiers: 2 });
      await key('s', 'KeyS', 83, 2);
      await cdp.call('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Control', code: 'ControlLeft', windowsVirtualKeyCode: 17, nativeVirtualKeyCode: 17, modifiers: 0 });
    }, async value => !value.dirty && value.text === EXPECTED && (await readFile(request.file)).equals(Buffer.from(EXPECTED, 'utf8')),
    { input_method: 'CDP Ctrl+S shortcut', disk_empty_before_save: savedBefore });
    const disk = await readFile(request.file);
    if (!disk.equals(Buffer.from(EXPECTED, 'utf8'))) fail('DiskVerification');
    await capture('after', await state());
    const ws_closed = await cdp.close(); cdp = null;
    if (!ws_closed) fail('CDPDisconnectUnconfirmed');
    const result = { passed: true, actions, save_via: 'CDP Ctrl+S', frames,
      disk_empty_before_save: savedBefore, dirty_before_save: dirtyBefore, dirty_after_save: false,
      file_sha256: sha(disk), file_size: disk.length, exact_file_bytes_verified: true,
      ws_closed, code_closed_by_helper: false, model_calls: 0,
      owner_heartbeat_checked: true,
      input_scope: 'owned VSCode renderer input; no OS input, Runtime, scripts, Monaco API or commands' };
    await writeRecord(path.join(evidence, 'session.json'), { state: 'VERIFIED', actions: actions.length, ws_closed });
    await writeRecord(path.join(evidence, 'report.json'), result, true);
    return result;
  } catch (error) {
    const error_type = error instanceof ProbeError ? error.code : 'ProbeFailed';
    if (activeIntent && activeJournal) {
      try { await writeRecord(activeJournal, { ...activeIntent, state: 'UNKNOWN', error_type }); } catch {}
    }
    const ws_closed = cdp ? await cdp.close() : error.ws_closed ?? true;
    const result = { passed: false, error_type, actions, frames, ws_closed, code_closed_by_helper: false,
      model_calls: 0, disk_empty_before_save: savedBefore, dirty_before_save: dirtyBefore };
    if (ownedEvidence) {
      try {
        await writeRecord(path.join(evidence, 'session.json'), { state: activeIntent ? 'UNKNOWN' : error_type === 'Cancelled' ? 'CANCELLED' : 'FAILED', error_type, ws_closed });
        await writeRecord(path.join(evidence, 'report.json'), result, true);
      } catch {}
    }
    return result;
  }
}

async function main() {
  let raw = '';
  try {
    process.stdin.setEncoding('utf8');
    for await (const chunk of process.stdin) {
      raw += chunk; if (Buffer.byteLength(raw) > 16384) fail('InvalidRequest');
      const newline = raw.indexOf('\n');
      if (newline >= 0) { if (raw.slice(newline + 1).trim()) fail('InvalidRequest'); raw = raw.slice(0, newline); break; }
    }
    const result = await runProbe(JSON.parse(raw));
    // Full evidence remains local. Console output contains only small metadata.
    const output = { passed: result.passed, error_type: result.error_type, actions: result.actions.length,
      save_via: result.passed ? result.save_via : undefined, frames: result.frames.map(frame => ({ frame_id: frame.frame_id,
        path: frame.path, sha256: frame.sha256, stage: frame.stage })),
      disk_empty_before_save: result.disk_empty_before_save, dirty_before_save: result.dirty_before_save,
      exact_file_bytes_verified: result.exact_file_bytes_verified || false, file_sha256: result.file_sha256,
      file_size: result.file_size, ws_closed: result.ws_closed, code_closed_by_helper: false, model_calls: 0 };
    output.owner_heartbeat_checked = result.owner_heartbeat_checked || false;
    process.stdout.write(JSON.stringify(output) + '\n'); process.exitCode = result.passed ? 0 : 1;
  } catch {
    process.stdout.write(JSON.stringify({ passed: false, error_type: 'InvalidRequest', actions: 0, frames: [], code_closed_by_helper: false }) + '\n');
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) await main();
