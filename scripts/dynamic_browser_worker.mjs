// Browser requests either receive bounded, trusted responses from the parent or are aborted.
import { createHash, randomUUID } from 'node:crypto';
import readline from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { chromium } from '../frontend/node_modules/playwright/index.mjs';
import { chooseOption, clickObserved, inspectTarget, prepareQuery, readCanonicalURL, readDocument } from './dynamic_browser_dom.mjs';

const VIEWPORT = {width: 1152, height: 768};
const ACTION_TIMEOUT = 4000;
const FRAME_AGE_LIMIT = 120000;
const TAB_LIMIT = 6;
const RESOURCE_LIMIT = 300;
const RESOURCE_TIMEOUT = 8000;
const NAVIGATION_TIMEOUT = 9000;
const input = readline.createInterface({input: process.stdin, crlfDelay: Infinity});
let launch;
let session;
let busy = false;
let closing;

class Blocked extends Error {
  constructor(code, networkError) {
    super(code);
    this.code = code;
    this.networkError = networkError;
  }
}

function closeBrowser() {
  closing ??= Promise.resolve().then(async () => {
    const browser = await launch?.catch(() => null);
    const confirmed = !browser || await browser.close().then(() => !browser.isConnected(), () => false);
    input.close();
    process.stdout.write(JSON.stringify({cleanup_confirmed: confirmed}) + '\n',
      () => process.exit(confirmed ? 0 : 1));
  });
  return closing;
}

function headers(mode) {
  const fixture = mode === 'fixture';
  const live = mode === 'live';
  const policy = [
    "default-src 'none'", "base-uri 'none'", "frame-src 'none'", "worker-src 'none'",
    live ? "script-src https: 'unsafe-inline'" : fixture ? "script-src 'self' 'unsafe-inline'" : "script-src 'none'",
    live ? "style-src https: 'unsafe-inline'" : fixture ? "style-src 'self' 'unsafe-inline'" : "style-src 'unsafe-inline'",
    live ? "img-src https: data:" : fixture ? "img-src 'self' data:" : "img-src 'none'",
    live ? "connect-src https:" : fixture ? "connect-src 'self'" : "connect-src 'none'",
    live ? "form-action https:" : fixture ? "form-action 'self'" : "form-action 'none'",
  ];
  if (live) policy.push('font-src https:', 'sandbox allow-same-origin allow-scripts allow-forms allow-popups');
  else if (!fixture) policy.push('sandbox allow-same-origin');
  return {
    'content-security-policy': policy.join('; '),
    'permissions-policy': ['camera', 'microphone', 'geolocation', 'display-capture', 'midi', 'payment',
      'publickey-credentials-get', 'publickey-credentials-create', 'usb', 'serial', 'hid', 'clipboard-read',
      'clipboard-write', 'local-fonts', 'window-management'].map(name => name + '=()').join(', '),
    'referrer-policy': 'no-referrer',
    'x-content-type-options': 'nosniff',
    'x-dns-prefetch-control': 'off',
  };
}

async function evaluate(cdp, world, fn, argument, userGesture = false) {
  const {result, exceptionDetails} = await cdp.send('Runtime.callFunctionOn', {
    functionDeclaration: fn.toString(), executionContextId: world,
    arguments: [{value: argument}], returnByValue: true, silent: true, userGesture,
  });
  if (exceptionDetails) throw new Blocked('capture_failed');
  return result.value;
}

class BrowserSession {
  constructor({mode, url, routes, site_scope, scope_value, search_enabled, query}) {
    this.mode = mode;
    this.origin = new URL(url).origin;
    this.siteScope = mode !== 'fixture' && site_scope === true;
    this.scopeValue = scope_value;
    this.query = query;
    this.searchEnabled = mode === 'snapshot' && search_enabled === true;
    this.routes = new Map();
    this.installRoutes(routes);
    this.tabs = new Map();
    this.popups = new Set();
    this.resourceRequests = 0;
    this.pendingResources = new Map();
    this.documentReceipts = new Map();
    this.redirects = new Map();
    this.navigations = new Set();
  }

  authorizedURL(value) {
    const key = this.routeKey(value);
    return key && (this.mode !== 'snapshot' || this.routes.has(key)) ? key : null;
  }

  routeKey(value, document = true) {
    try {
      const url = new URL(value);
      const inScope = this.mode === 'live' && this.siteScope
        ? url.hostname === this.scopeValue || url.hostname.endsWith('.' + this.scopeValue)
        : this.siteScope || url.origin === this.origin;
      if ((!document || inScope) && url.protocol === 'https:' && !url.port && !url.username && !url.password
          && !url.pathname.startsWith('//') && url.href.length <= 2048) {
        url.hash = '';
        return url.href;
      }
    } catch {}
    return null;
  }

  installRoutes(routes) {
    for (const [url, response] of Object.entries(routes)) {
      const key = this.routeKey(url);
      if (!key || this.routes.has(key)) throw new Blocked('invalid_site');
      this.routes.set(key, response);
    }
  }

  block(code, networkError) {
    if (this.failure) return;
    this.failure = code;
    this.failureNetworkError = networkError;
  }

  check() {
    if (this.failure) throw new Blocked(this.failure, this.failureNetworkError);
  }

  broker(request, {key, navigation, source, id}) {
    return new Promise(resolve => {
      const finish = response => {
        clearTimeout(timeout);
        this.pendingResources.delete(id);
        resolve(response);
      };
      const timeout = setTimeout(() => finish({blocked: 'browser_timeout'}), RESOURCE_TIMEOUT);
      this.pendingResources.set(id, finish);
      process.stdout.write(JSON.stringify({event: 'resource', id, url: key, method: request.method(),
        resource_type: request.resourceType(), navigation, source_url: source}) + '\n');
    });
  }

  async routeLive(route, request, navigation, id) {
    const key = this.routeKey(request.url(), navigation);
    let frame;
    try { frame = request.frame(); } catch {} // An initial popup request has no frame yet.
    if (this.failure || !key || frame?.parentFrame() || request.method() !== 'GET') {
      if (navigation && !this.failure) this.block(request.method() === 'GET' ? 'scope' : 'read_only');
      await route.abort('blockedbyclient');
      return;
    }
    const source = this.authorizedURL(frame?.url()) ?? this.authorizedURL(this.active?.page.url());
    const redirect = navigation && this.redirects.get(key);
    const staged = navigation ? this.routes.get(key) : null;
    if (staged) this.routes.delete(key);
    const {response, blocked, network_error} = staged ? {response: staged}
      : await this.broker(request, {key, navigation, source, id});
    if (navigation && (!response || response.status >= 400)) {
      this.block(blocked ?? (response?.status === 401 ? 'authentication' : 'navigation_failed'), network_error);
    }
    if (this.failure || !response) {
      await route.abort('blockedbyclient');
      return;
    }
    const destination = this.routeKey(response.url, navigation);
    if (navigation && destination && destination !== key && !this.routes.has(destination)) {
      // Chromium bypasses Playwright's request route on HTTP redirects. The
      // temporary document starts a new intercepted load within the same tab,
      // including a popup whose Playwright frame has yet to be published.
      this.routes.set(destination, response);
      let resolve;
      const wait = new Promise(done => { resolve = done; });
      const finish = () => {
        clearTimeout(timeout);
        this.redirects.delete(destination);
        this.routes.delete(destination);
        resolve();
      };
      const timeout = setTimeout(() => {
        this.block('navigation_failed');
        finish();
      }, NAVIGATION_TIMEOUT);
      this.redirects.set(destination, {wait, finish});
      const location = JSON.stringify(destination).replaceAll('<', '\\u003c');
      await route.fulfill({
        status: 200, contentType: 'text/html; charset=utf-8',
        body: '<!doctype html><script>location.replace(' + location + ')</script>', headers: headers(this.mode),
      });
      return;
    }
    const relativeBase = value => new URL('.', value).href;
    if (!destination || (destination !== key && (navigation || relativeBase(destination) !== relativeBase(key)))) {
      if (navigation) this.block('scope');
      await route.abort('blockedbyclient');
      return;
    }
    const policy = headers(this.mode);
    const cors = response.headers?.['access-control-allow-origin'];
    if (cors === '*' || (cors && source && cors === new URL(source).origin)) policy['access-control-allow-origin'] = cors;
    if (navigation) this.documentReceipts.set(key, response.collected_at ?? null);
    await route.fulfill({status: response.status, contentType: response.content_type,
      body: Buffer.from(response.body_base64, 'base64'), headers: policy});
    if (redirect) redirect.finish();
  }

  async route(route) {
    const request = route.request();
    const navigation = request.isNavigationRequest();
    if (++this.resourceRequests > RESOURCE_LIMIT) this.block('resource_limit');
    if (this.mode === 'live') {
      const pending = this.routeLive(route, request, navigation, this.resourceRequests);
      if (navigation) this.navigations.add(pending);
      try { await pending; } finally { this.navigations.delete(pending); }
      return;
    }
    const response = this.routes.get(this.routeKey(request.url()));
    if (request.method() !== 'GET') this.block('read_only');
    if (navigation && !response) this.block('scope');
    if (navigation && response?.status >= 400) {
      const missing = this.mode === 'fixture' && [404, 410].includes(response.status)
        ? {code: 'network_response', http_status: response.status} : undefined;
      this.block(response.status === 401 ? 'authentication' : 'navigation_failed', missing);
    }
    if (this.failure || !response || (this.mode === 'snapshot' && !navigation)) {
      await route.abort('blockedbyclient');
    } else {
      await route.fulfill({
        status: response.status, contentType: response.content_type, body: response.body,
        headers: headers(this.mode),
      });
    }
  }

  addTab(page) {
    const tab = {id: randomUUID(), page};
    this.tabs.set(page, tab);
    page.on('dialog', dialog => {
      this.block('browser_dialog');
      void dialog.dismiss().catch(() => {});
    });
    page.on('download', download => {
      this.block('download');
      void download.cancel().catch(() => {});
    });
    page.on('filechooser', () => this.block('file_picker'));
    page.on('crash', () => this.block('capture_failed'));
    page.on('framenavigated', frame => {
      if (frame !== page.mainFrame() || frame.url() === 'about:blank') return;
      if (!this.authorizedURL(frame.url())) this.block('scope');
    });
    page.on('close', () => this.tabs.delete(page));
    return tab;
  }

  trackPopup(page) {
    // Subscribe immediately so a dialog or a download during the first navigation cannot be missed.
    this.addTab(page);
    const adoption = (async () => {
      const opener = await page.opener();
      // A noopener page is still owned by this exclusive browser context.
      if (opener === page || (opener ? !this.tabs.has(opener) : this.mode !== 'live')) throw new Blocked('popup_scope');
      if (this.tabs.size > TAB_LIMIT) throw new Blocked('resource_limit');
      await page.waitForURL(url => this.authorizedURL(url.href) !== null,
        {waitUntil: 'domcontentloaded', timeout: this.mode === 'live' ? NAVIGATION_TIMEOUT : ACTION_TIMEOUT});
    })().catch(error => this.block(error instanceof Blocked ? error.code : 'popup_scope'));
    this.popups.add(adoption);
    void adoption.finally(() => this.popups.delete(adoption));
  }

  async start(url) {
    launch = chromium.launch({
      channel: 'msedge', headless: true, chromiumSandbox: true, timeout: 6000,
      // Keep the Playwright offline context and route policy backed by a fail-closed
      // resolver and proxy, including Chromium's default loopback bypass.
      args: [
        '--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=http://flowcraft.invalid:9',
        '--proxy-bypass-list=<-loopback>', '--disable-quic', '--no-pings',
        '--force-webrtc-ip-handling-policy=disable_non_proxied_udp', '--deny-permission-prompts',
      ],
    });
    const browser = await launch;
    if (closing) return;
    this.context = await browser.newContext({
      javaScriptEnabled: this.mode !== 'snapshot', offline: true, acceptDownloads: false,
      serviceWorkers: 'block', permissions: [], viewport: VIEWPORT, deviceScaleFactor: 1,
    });
    await this.context.routeWebSocket('**/*', socket => socket.close({code: 1008, reason: 'read-only session'}));
    await this.context.route('**/*', route => this.route(route).catch(async () => {
      if (!closing) this.block('navigation_failed');
      await route.abort('blockedbyclient').catch(() => {});
    }));
    const page = await this.context.newPage();
    this.active = this.addTab(page);
    this.context.on('page', other => {
      if (!this.openingSnapshotTab) this.trackPopup(other);
    });
    try {
      await page.goto(url, {waitUntil: 'domcontentloaded', timeout: this.mode === 'live' ? NAVIGATION_TIMEOUT : ACTION_TIMEOUT});
    } catch {
      this.check();
      throw new Blocked('navigation_failed');
    }
    this.check();
    if (this.mode === 'snapshot' && this.authorizedURL(page.url()) !== this.routeKey(url)) throw new Blocked('scope');
  }

  async activeTab() {
    await Promise.allSettled(this.navigations);
    await Promise.all(this.popups);
    await Promise.all([...this.redirects.values()].map(redirect => redirect.wait));
    this.check();
    const tab = this.active;
    if (!tab || !this.tabs.has(tab.page) || !this.authorizedURL(tab.page.url())) throw new Blocked('scope');
    return tab;
  }

  observationOptions() {
    return {mode: this.mode, origin: this.origin, siteScope: this.siteScope, scopeValue: this.scopeValue,
      searchEnabled: this.searchEnabled, query: this.query ?? null};
  }

  async waitForPageChange(frame, expectedText) {
    const deadline = performance.now() + 1500;
    const previous = JSON.stringify(frame.data);
    const normalize = value => value.normalize('NFKC').toLowerCase().replace(/\s+/g, ' ').trim();
    const expected = expectedText && normalize(expectedText);
    do {
      this.check();
      if (this.active !== frame.tab || frame.tab.page.url() !== frame.url || this.tabs.size !== frame.tabURLs.size)
        return 'changed';
      try {
        const current = await evaluate(frame.tab.cdp, frame.world, readDocument, this.observationOptions());
        if (current?.authentication) throw new Blocked('authentication');
        if (expected) {
          if ([current?.title, current?.text, ...(current?.controls || []).map(item => item.label)]
              .some(value => typeof value === 'string' && normalize(value).includes(expected))) return 'matched';
        } else if (JSON.stringify(current) !== previous) return 'changed';
      } catch (error) {
        if (error instanceof Blocked) throw error;
        // A navigation can retire the old isolated world. capture() verifies the new document.
        return 'resample';
      }
      await delay(100);
    } while (performance.now() < deadline);
    return 'timeout';
  }

  async capture(actionResult = null, before = null) {
    const tab = await this.activeTab();
    const options = this.observationOptions();
    tab.cdp ??= await this.context.newCDPSession(tab.page);
    const cdp = tab.cdp;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const source = tab.page.url();
        const {frameTree} = await cdp.send('Page.getFrameTree');
        const {executionContextId: world} = await cdp.send('Page.createIsolatedWorld', {
          frameId: frameTree.frame.id, worldName: 'flowcraft-browser-observation',
        });
        const live = this.mode === 'live';
        // For live pages, read the current DOM just after the screenshot. Font and
        // stylesheet completion can move otherwise valid controls during capture.
        const first = live ? null : await evaluate(cdp, world, readDocument, options);
        const canonical = live ? await evaluate(cdp, world, readCanonicalURL) : null;
        if (first?.authentication) throw new Blocked('authentication');
        const png = await tab.page.screenshot({type: 'png', animations: live ? 'allow' : 'disabled', timeout: ACTION_TIMEOUT});
        const observation = await evaluate(cdp, world, readDocument, options);
        const sameCanonical = canonical && await evaluate(cdp, world, readCanonicalURL) === canonical;
        this.check();
        if (observation?.authentication) throw new Blocked('authentication');
        if (!observation || source !== tab.page.url() || (!live && JSON.stringify(first) !== JSON.stringify(observation))) continue;
        const nav = await cdp.send('Page.getNavigationHistory');
        const previous = nav.entries[nav.currentIndex - 1]?.url;
        const tabs = [...this.tabs.values()].filter(value => this.authorizedURL(value.page.url())).map(value => ({
          id: value.id, url: value.page.url(), active: value === tab,
        }));
        const tabURLs = new Map(tabs.map(value => [value.id, value.url]));
        const frame = {
          id: randomUUID(), world, tab, url: source, observedAt: performance.now(), data: observation,
          canGoBack: !!previous && this.authorizedURL(previous) !== null,
          pixels: createHash('sha256').update(png).digest('hex'),
          targets: new Map(observation.controls.map((_, index) => [randomUUID(), index])),
          tabURLs,
        };
        this.frame = frame;
        const {authentication, controls, searchForms, ...publicData} = observation;
        const page = {frame_id: frame.id, url: source, ...publicData, tabs, can_go_back: frame.canGoBack,
          controls: [...frame.targets].map(([id, index]) => ({id, ...controls[index]})),
          collected_at: (live ? this.documentReceipts.get(this.routeKey(source))
            : this.routes.get(this.routeKey(source))?.collected_at) ?? null,
        };
        if (sameCanonical && this.authorizedURL(canonical)) page.canonical_url = canonical;
        if (actionResult) {
          page.action_result = {...actionResult};
          if (before && actionResult.state === 'observed' && !actionResult.evidence) {
            const tabsChanged = JSON.stringify([...before.tabURLs]) !== JSON.stringify([...tabURLs]);
            page.action_result.evidence = before.tab !== tab ? 'tab' : before.url !== source ? 'navigation'
              : tabsChanged ? 'tab'
              : JSON.stringify(before.data) !== JSON.stringify(observation) ? 'document'
              : before.pixels !== frame.pixels ? 'pixels' : null;
          }
        }
        const targetIDs = [...frame.targets.keys()];
        const search_forms = Object.fromEntries(searchForms.map(([index, form]) => [targetIDs[index], form]));
        return {page, search_forms, png: png.toString('base64')};
      } catch (error) {
        if (error instanceof Blocked) throw error;
        this.check();
      }
    }
    throw new Blocked('capture_failed');
  }

  currentFrame(action, tab) {
    const frame = this.frame;
    if (!frame || frame.id !== action.frame_id || frame.tab !== tab || frame.url !== tab.page.url()
        || performance.now() - frame.observedAt > FRAME_AGE_LIMIT) return null;
    return frame;
  }

  async clickTarget(action, frame) {
    const index = frame.targets.get(action.target);
    if (index === undefined) return null;
    const hit = await evaluate(frame.tab.cdp, frame.world, inspectTarget, index).catch(() => null);
    if (!hit || frame.url !== frame.tab.page.url()) return null;
    if (hit.row.blocked) throw new Blocked(hit.row.blocked);
    return {...hit, index};
  }

  async prepareSnapshot(action) {
    if (this.mode !== 'snapshot' || !['click', 'search'].includes(action.action)) throw new Blocked('invalid_action');
    const tab = await this.activeTab();
    const frame = this.currentFrame(action, tab);
    const hit = frame && await this.clickTarget(action, frame);
    return action.action === 'search' ? {search: hit?.search ?? null} : {href: hit?.row.href ?? null};
  }

  async snapshotNavigate(hit, navigation, action) {
    const matches = action === 'search' ? hit.search && JSON.stringify(navigation.search) === JSON.stringify(hit.search)
      : navigation.href === hit.row.href;
    const destination = this.authorizedURL(navigation.url);
    if (!matches || !destination) {
      throw new Blocked('scope');
    }
    let tab = this.active;
    if (hit.newTab) {
      if (this.tabs.size >= TAB_LIMIT) throw new Blocked('resource_limit');
      this.openingSnapshotTab = true;
      try {
        tab = this.addTab(await this.context.newPage());
      } finally {
        this.openingSnapshotTab = false;
      }
    }
    // The host approved the final URL and supplied its response. Chromium renders
    // that response without following a network redirect inside the browser.
    await tab.page.goto(navigation.url, {waitUntil: 'domcontentloaded', timeout: ACTION_TIMEOUT});
    if (this.authorizedURL(tab.page.url()) !== destination) throw new Blocked('scope');
  }

  async act(action, routes, navigation, query) {
    if (this.mode === 'snapshot') this.installRoutes(routes);
    const tab = await this.activeTab();
    const frame = this.currentFrame(action, tab);
    const stale = () => this.capture({action: action.action, state: 'stale'});
    if (!frame) return stale();
    const page = tab.page;
    const result = {action: action.action, state: 'observed'};
    try {
      if (['fill_query', 'press_enter'].includes(action.action)) {
        if (this.mode !== 'live' || typeof this.query !== 'string' || !this.query || query !== this.query) {
          throw new Blocked('invalid_action');
        }
        const hit = await this.clickTarget(action, frame);
        if (!hit) return stale();
        const press = action.action === 'press_enter';
        if (!hit.row.query_input || (press && !hit.row.query_filled)) throw new Blocked('read_only');
        const ready = await evaluate(tab.cdp, frame.world, prepareQuery, {index: hit.index, press});
        if (ready === 'unverified' || (!press && ready === 'ready' && frame.url !== page.url())) {
          throw new Blocked('input_unverified');
        }
        if (ready !== 'ready' || frame.url !== page.url()) return stale();
        if (press) {
          await page.keyboard.press('Enter');
          result.submitted_query = true;
          await delay(150);
          if (!page.isClosed()) await page.waitForLoadState('domcontentloaded', {timeout: NAVIGATION_TIMEOUT});
        } else {
          result.evidence = 'input';
        }
      } else if (action.action === 'click' || action.action === 'search') {
        const hit = await this.clickTarget(action, frame);
        if (!hit) return stale();
        if (action.action === 'search' || (this.mode === 'snapshot' && hit.row.href)) {
          if (!navigation) return stale();
          await this.snapshotNavigate(hit, navigation, action.action);
        } else {
          if (hit.choice) {
            const applied = await evaluate(tab.cdp, frame.world, chooseOption, hit.index);
            if (!applied) return stale();
          } else if (this.mode === 'live') {
            const applied = await evaluate(tab.cdp, frame.world, clickObserved, hit.index, true);
            if (!applied) return stale();
            if (applied.submittedQuery) result.submitted_query = true;
          } else {
            await page.mouse.click(...hit.point);
          }
          await delay(100);
          if (page.isClosed() && this.tabs.size === 1) this.active = this.tabs.values().next().value;
          if (!page.isClosed()) await page.waitForLoadState('domcontentloaded', {
            timeout: this.mode === 'live' ? NAVIGATION_TIMEOUT : ACTION_TIMEOUT,
          });
        }
      } else if (action.action === 'scroll') {
        const sign = ['up', 'left'].includes(action.direction) ? -1 : 1;
        const pixels = 530 * sign * action.amount;
        const vertical = ['up', 'down'].includes(action.direction);
        await page.mouse.move(VIEWPORT.width / 2, VIEWPORT.height / 2);
        await page.mouse.wheel(vertical ? 0 : pixels, vertical ? pixels : 0);
        await delay(100);
      } else if (action.action === 'back') {
        if (!frame.canGoBack) throw new Blocked('scope');
        await page.goBack({waitUntil: 'domcontentloaded', timeout: ACTION_TIMEOUT});
      } else if (action.action === 'switch_tab') {
        const candidate = [...this.tabs.values()].find(item => item.id === action.target);
        if (!candidate || frame.tabURLs.get(candidate.id) !== candidate.page.url()) return stale();
        this.active = candidate;
      } else if (action.action === 'wait') {
        result.wait_condition = action.text ? 'visible_text' : 'page_change';
        result.wait_outcome = await this.waitForPageChange(frame, action.text);
      } else {
        throw new Blocked('invalid_action');
      }
    } catch (error) {
      this.check();
      throw error instanceof Blocked ? error : new Blocked('navigation_failed');
    }
    return this.capture(result, frame);
  }
}

async function handle(message) {
  if (message.op === 'open' && !session) {
    session = new BrowserSession(message);
    await session.start(message.url);
    return {ready: true};
  }
  if (message.op === 'observe') return session.capture();
  if (message.op === 'prepare_snapshot') return session.prepareSnapshot(message.action);
  if (message.op === 'act') return session.act(message.action, message.routes, message.navigation, message.query);
  throw new Blocked('invalid_action');
}

input.on('line', line => {
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    void closeBrowser();
    return;
  }
  if (message.op === 'resource_result' && session?.mode === 'live' && !closing) {
    session.pendingResources.get(message.id)?.(message);
    return;
  }
  if (message.op === 'close' || busy || closing) {
    void closeBrowser();
    return;
  }
  busy = true;
  void handle(message).then(result => {
    if (!closing) process.stdout.write(JSON.stringify(result) + '\n');
  }, error => {
    const known = error instanceof Blocked;
    const code = known ? error.code : message.op === 'open' ? 'browser_unavailable' : 'capture_failed';
    if (!closing) process.stdout.write(JSON.stringify({blocked: code, network_error: known ? error.networkError : undefined}) + '\n');
  }).finally(() => { busy = false; });
});
input.on('close', () => { void closeBrowser(); });
