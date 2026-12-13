// These fixed functions run in an isolated CDP world. Page scripts cannot replace them.
export function readCanonicalURL() {
  const links = document.head?.querySelectorAll('link[rel~="canonical" i]');
  if (links?.length !== 1) return null;
  const raw = links[0].getAttribute('href');
  if (!raw?.trim() || raw.length > 2048 || /[\p{Cc}\p{Cf}]/u.test(raw)) return null;
  try {
    const url = new URL(raw, document.baseURI);
    if (url.protocol === 'https:' && url.origin === location.origin && !url.username && !url.password
        && !url.hash && !url.pathname.startsWith('//') && url.href.length <= 2048) return url.href;
  } catch {}
  return null;
}

export function readDocument({mode, origin, siteScope, scopeValue, searchEnabled, query}) {
  const viewport = {width: innerWidth, height: innerHeight};
  const clean = (value, limit) => (value || '').replace(/[\p{Cc}\p{Cf}\s]+/gu, ' ').trim().slice(0, limit);
  const onscreen = rect => rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0
    && rect.left < viewport.width && rect.top < viewport.height;
  const visible = element => !element.closest('[inert],[aria-hidden="true"]')
    && getComputedStyle(element).visibility === 'visible' && onscreen(element.getBoundingClientRect());
  const modalFor = () => [...document.querySelectorAll('dialog[open],[aria-modal="true"][role="dialog"],[aria-modal="true"][role="alertdialog"]')]
    .filter(visible).at(-1);
  const modal = modalFor();
  const root = modal || document.body;
  let imageSubmitForms;
  const knownControls = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'select', 'summary',
    'select:not([multiple]) option',
    '[role="button"]', '[role="link"]', '[role="menuitem"]', '[role="tab"]',
    '[role="option"]', '[role="checkbox"]', '[role="radio"]', '[role="switch"]',
  ].join(',');
  const candidates = mode === 'live' ? knownControls + ',[class*="search" i],[id*="search" i]' : knownControls;

  function label(element) {
    const refs = (element.getAttribute('aria-labelledby') || '').trim().split(/\s+/, 8);
    const referenced = refs.map(id => document.getElementById(id)?.textContent || '').join(' ').trim();
    const associated = Array.from(element.labels || [], item => item.textContent).join(' ').trim();
    return clean(referenced || element.getAttribute('aria-label') || associated || element.innerText
      || element.querySelector('img[alt]')?.getAttribute('alt') || element.getAttribute('title')
      || (['button', 'submit', 'reset'].includes(element.type) ? element.value : ''), 180);
  }

  function anchorURL(element) {
    const link = element.closest('a[href]');
    if (!link) return {href: null, risk: null, newTab: false};
    if (link.hasAttribute('download')) return {href: null, risk: 'download', newTab: false};
    try {
      const url = new URL(link.getAttribute('href'), document.baseURI);
      if (inScope(url)) {
        const target = link.getAttribute('target')?.toLowerCase() || '_self';
        return {href: url.href, risk: null, newTab: !['_self', '_top', '_parent'].includes(target)};
      }
    } catch {}
    return {href: null, risk: 'scope', newTab: false};
  }

  function inScope(url) {
    const inSite = siteScope && (mode !== 'live' || url.hostname === scopeValue || url.hostname.endsWith('.' + scopeValue));
    return url.protocol === 'https:' && (inSite || url.origin === origin) && !url.port && !url.username && !url.password
      && !url.pathname.startsWith('//') && url.href.length <= 2048;
  }

  const searchLabel = value => /(?:\bsearch\b|^查询$|搜索|检索|搜尋|サーチ|検索)/iu.test(value);
  const markerWords = element => [element.id, element.getAttribute('class')].filter(Boolean).join(' ')
    .replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase().split(/[^a-z0-9]+/);
  const searchMarker = element => markerWords(element).some(word => word === 'search'
    || /^search(?:field|input|box|form|bar)$/.test(word));
  const searchContainer = element => element && ['div', 'span', 'label', 'fieldset', 'form'].includes(element.localName)
    && searchMarker(element) && element.querySelectorAll('input:not([type=hidden])').length === 1;
  const searchButton = element => {
    const words = markerWords(element);
    return (words.includes('search') && words.some(word => /^(?:btn|button|submit|trigger)$/.test(word)))
      || words.some(word => /^(?:search)(?:btn|button|submit|trigger)$/.test(word));
  };
  const privateField = element => /(?:pass(?:word|code)?|pin|login|sign.?in|credential|auth|token|secret|csrf|user.?name|e.?mail|tel(?:ephone)?|phone|otp|one-time-code|cc-)/iu
    .test([element.name, element.id, element.autocomplete, label(element)].filter(Boolean).join(' '));

  function safeGET(form, submitter) {
    if (!form || form.elements.length > 24) return false;
    const method = (submitter?.getAttribute('formmethod') ?? form.getAttribute('method') ?? 'get').trim().toLowerCase();
    if (method !== 'get') return false;
    try {
      const action = submitter?.getAttribute('formaction') ?? form.getAttribute('action') ?? '';
      if (!inScope(action ? new URL(action, document.baseURI) : new URL(document.URL))) return false;
    } catch { return false; }
    for (const control of form.elements) {
      if (control.matches(':disabled') || ['FIELDSET', 'OUTPUT'].includes(control.tagName)) continue;
      if (privateField(control) || ['password', 'file', 'email', 'tel', 'textarea'].includes(control.type)) return false;
    }
    imageSubmitForms ??= new Set(Array.from(document.querySelectorAll('input[type="image"]:not(:disabled)'), input => input.form));
    return !imageSubmitForms.has(form);
  }

  function queryControl(element) {
    if (mode !== 'live' || typeof query !== 'string' || !query || element.localName !== 'input'
        || !['search', 'text'].includes(element.type) || element.readOnly || privateField(element)
        || (element.maxLength >= 0 && query.length > element.maxLength)) return false;
    const form = element.form;
    if (form && (!safeGET(form) || Array.from(form.elements).some(control => control.type === 'submit'
        && !control.matches(':disabled') && !safeGET(form, control)))) return false;
    return element.type === 'search' || element.getAttribute('role') === 'searchbox'
      || !!element.closest('search,[role="search"]') || /^(q|query|keyword|keywords|search)$/iu.test(element.name)
      || searchMarker(element) || [element.parentElement, element.parentElement?.parentElement].some(searchContainer)
      || searchLabel(label(element)) || searchLabel(element.placeholder || '')
      || !!(form && Array.from(form.elements).some(control => control.type === 'submit' && searchLabel(label(control))));
  }

  function searchForm(element) {
    if (!searchEnabled || element.localName !== 'input' || !['search', 'text'].includes(element.type)
        || !element.name || element.readOnly) return null;
    const form = element.form;
    if (!form || (form.getAttribute('method') || 'get').trim().toLowerCase() !== 'get'
        || !['', '_self'].includes((form.getAttribute('target') || '').toLowerCase())
        || form.elements.length > 24) return null;
    const semanticSearch = element.type === 'search' || element.getAttribute('role') === 'searchbox'
      || !!form.closest('search,[role="search"]');
    const snapshotSearchLabel = value => /^(?:search(?: (?:catalog|records|this site))?|site search|(?:站内|全站)?(?:搜索|检索))$/i.test(value);
    let labelledSearch = snapshotSearchLabel(label(element));
    const fixed = [];
    let submit = false;
    for (const control of form.elements) {
      if (control === element || control.matches(':disabled') || ['FIELDSET', 'OUTPUT'].includes(control.tagName)) continue;
      if (control.type === 'submit') {
        if (submit || control.name || ['formaction', 'formmethod', 'formenctype', 'formtarget', 'formnovalidate']
          .some(attribute => control.hasAttribute(attribute))) return null;
        submit = true;
        if (!semanticSearch && !labelledSearch && snapshotSearchLabel(label(control)) && root.contains(control)
            && !control.matches('[aria-disabled="true"]') && visible(control)
            && control.checkVisibility({opacityProperty: true}) && pointFor(control, control.getBoundingClientRect())) {
          labelledSearch = true;
        }
        continue;
      }
      if (control.tagName !== 'INPUT' || control.type !== 'hidden') return null;
      if (control.name) {
        if (fixed.length === 12 || control.name.length > 120 || control.value.length > 240) return null;
        fixed.push([control.name, control.value]);
      }
    }
    // Image submitters are omitted from HTMLFormControlsCollection.
    imageSubmitForms ??= new Set(Array.from(document.querySelectorAll('input[type="image"]:not(:disabled)'),
      input => input.form));
    if (imageSubmitForms.has(form)) return null;
    try {
      const action = form.getAttribute('action')?.trim();
      if (!semanticSearch && (!action || !labelledSearch)) return null;
      const url = action ? new URL(action, document.baseURI) : new URL(document.URL);
      if (url.href.length <= 2048 && element.name.length <= 120) {
        return {action: url.href, field: element.name, fixed};
      }
    } catch {}
    return null;
  }

  function pointFor(element, rect) {
    const x = Math.max(0, rect.left);
    const y = Math.max(0, rect.top);
    const right = Math.min(viewport.width, rect.right);
    const bottom = Math.min(viewport.height, rect.bottom);
    for (const [dx, dy] of [[.5, .5], [.25, .5], [.75, .5], [.5, .25], [.5, .75]]) {
      const point = [x + (right - x) * dx, y + (bottom - y) * dy];
      if (element.contains(document.elementFromPoint(...point))) {
        return {point, bounds: [x, y, right - x, bottom - y].map(Math.round)};
      }
    }
    return null;
  }

  function describe(element) {
    if (!element.isConnected || !root?.contains(element) || !visible(element)
        || element.matches(':disabled,[aria-disabled="true"]')) return null;
    const hit = pointFor(element, element.getBoundingClientRect());
    if (!hit) return null;
    const {href, risk: linkRisk, newTab} = anchorURL(element);
    let risk = linkRisk;
    if (element.type === 'file' || element.closest('label')?.control?.type === 'file') risk = 'file_picker';
    if (element.type === 'password') risk = 'authentication';
    if (element.form && ['submit', 'image'].includes(element.type)
        && (mode === 'snapshot' || (element.getAttribute('formmethod') || element.form.method).toLowerCase() !== 'get')) {
      risk = 'read_only';
    }
    if (mode === 'live' && element.form && ['submit', 'image'].includes(element.type) && !safeGET(element.form, element)) {
      risk = 'read_only';
    }
    const tag = element.localName;
    const search = mode === 'snapshot' ? searchForm(element) : null;
    const declaredRole = element.getAttribute('role');
    const searchIcon = mode === 'live' && ['div', 'span'].includes(tag) && searchButton(element)
      && !element.querySelector('a,button,input,select,textarea') && typeof element.click === 'function';
    if (mode === 'live' && !searchIcon && !element.matches(knownControls)) return null;
    const implicitRole = searchIcon ? 'button' : tag === 'a' ? 'link' : tag === 'select' ? 'combobox' : tag === 'summary' ? 'disclosure'
      : tag === 'input' ? (element.type === 'search' ? 'searchbox' : element.type) : tag;
    const role = search ? 'search' : declaredRole && declaredRole !== 'search' ? declaredRole : implicitRole;
    const selected = element.getAttribute('aria-selected') ?? element.getAttribute('aria-pressed')
      ?? element.getAttribute('aria-checked');
    const row = {
      role: clean(role, 32),
      label: label(element) || (search ? clean(element.placeholder, 180) || '搜索' : ''), href, bounds: hit.bounds,
      selected: selected === null ? (['checkbox', 'radio'].includes(element.type) ? element.checked : null) : selected === 'true',
      expanded: element.getAttribute('aria-expanded') === 'true'
        || (tag === 'summary' && element.parentElement?.hasAttribute('open')),
      blocked: risk,
    };
    if (queryControl(element) && !risk) {
      row.query_input = true;
      row.focused = document.activeElement === element;
      const placeholder = clean(element.placeholder, 180);
      if (placeholder) row.placeholder = placeholder;
      if (globalThis.flowcraftFilledQueryControl === element && element.value === query) row.query_filled = true;
    } else if (mode === 'live' && !risk && !href && (searchIcon || tag === 'button' || ['button', 'submit'].includes(element.type)
        || declaredRole === 'button') && (element.type === 'submit' && element.form || searchLabel(row.label) || searchButton(element))) {
      row.query_trigger = true;
      const filled = globalThis.flowcraftFilledQueryControl;
      if (filled?.isConnected && queryControl(filled) && filled.value === query && root.contains(filled)) {
        const form = element.form || element.closest('form');
        if (form ? form === filled.form : !filled.form && element.parentElement === filled.parentElement) {
          row.query_submit = true;
        }
      }
    }
    if (href && element.closest('a[href]')?.rel.toLowerCase().split(/\s+/).includes('next')) row.rel = 'next';
    return {row, point: hit.point, newTab, search};
  }

  function describeTarget(element) {
    if (element.localName !== 'option') return describe(element);
    const select = element.closest('select');
    if (!select || select.multiple || element.matches(':disabled')) return null;
    const parent = describe(select);
    if (!parent) return null;
    return {
      ...parent,
      row: {...parent.row, role: 'option', label: clean(element.label, 180), selected: element.selected,
        field: parent.row.label},
      choice: {index: element.index, value: element.value},
    };
  }

  function observedRanking() {
    if (mode !== 'snapshot' || modal || !root) return [];
    const visibleCell = cell => visible(cell) && pointFor(cell, cell.getBoundingClientRect());
    const ranking = [];
    for (const table of [...root.querySelectorAll('table')].slice(0, 24)) {
      if (table.tHead?.rows.length !== 1) continue;
      const headers = [...table.tHead.rows[0].cells];
      if (headers.length > 24 || !headers.every(cell => cell.localName === 'th' && cell.colSpan === 1 && cell.rowSpan === 1)) continue;
      const rankIndex = headers.findIndex(cell => /^(?:rank|排名|名次)$/i.test(clean(cell.innerText, 24)));
      const sorted = headers.filter(cell => ['ascending', 'descending'].includes(cell.getAttribute('aria-sort')));
      if (rankIndex < 0 || sorted.length !== 1 || !visibleCell(sorted[0]) || !visibleCell(headers[rankIndex])) continue;
      const metricIndex = headers.indexOf(sorted[0]);
      if (metricIndex === rankIndex) continue;
      const entries = [];
      for (const tbody of table.tBodies) {
        for (const row of tbody.rows) {
          const cells = [...row.cells];
          if (cells.length !== headers.length || cells.some(cell => cell.colSpan !== 1 || cell.rowSpan !== 1)
              || !visibleCell(cells[rankIndex]) || !visibleCell(cells[metricIndex])) continue;
          const links = [...row.querySelectorAll('a[href]')].filter(visibleCell).map(link => anchorURL(link).href);
          const hrefs = [...new Set(links)];
          if (hrefs.length !== 1 || !hrefs[0]) continue;
          entries.push({rank: clean(cells[rankIndex].innerText, 8), score: clean(cells[metricIndex].innerText, 64), href: hrefs[0]});
          if (entries.length > 50) break;
        }
        if (entries.length > 50) break;
      }
      if (entries.length && entries.length <= 50) ranking.push({metric: clean(sorted[0].innerText, 120),
        direction: sorted[0].getAttribute('aria-sort') === 'ascending' ? 'asc' : 'desc', entries});
      if (ranking.length === 4) return [];
    }
    return ranking;
  }

  const targets = [];
  const controls = [];
  const searchForms = [];
  let truncated = false;
  let scannedControls = 0;
  for (const element of root?.querySelectorAll(candidates) || []) {
    if (++scannedControls > 4000) {
      truncated = true;
      break;
    }
    const described = describeTarget(element);
    if (!described) continue;
    if (controls.length >= 96) {
      truncated = true;
      break;
    }
    targets.push({element, signature: signature(described)});
    if (described.search) searchForms.push([controls.length, described.search]);
    controls.push(described.row);
  }
  // Only this isolated world retains element references for the current observation.
  const controlsTruncated = truncated;
  function signature(target) {
    if (!target) return null;
    if (mode !== 'live') return JSON.stringify(target);
    const {point, ...binding} = target;
    const {focused, query_filled, bounds, placeholder, ...row} = target.row;
    if (row.query_input) delete row.label;
    return JSON.stringify({...binding, row});
  }
  function inspect(index) {
    const target = targets[index];
    if (!target || (modalFor() || document.body) !== root) return null;
    const current = describeTarget(target.element);
    return signature(current) === target.signature ? current : null;
  }
  globalThis.flowcraftObservedTarget = index => {
    const current = inspect(index);
    return current && {row: current.row, point: current.point, newTab: current.newTab, choice: !!current.choice,
      search: current.search};
  };
  globalThis.flowcraftClickObserved = index => {
    const current = inspect(index);
    const element = targets[index]?.element;
    if (mode !== 'live' || !current || current.row.blocked || typeof element.click !== 'function') return null;
    const filled = globalThis.flowcraftFilledQueryControl;
    const submittedQuery = current.row.query_submit || current.row.query_trigger && filled?.isConnected && queryControl(filled)
      && filled.value === query && root?.contains(filled) && (element.form && element.form === filled.form
        || !element.form && (searchLabel(current.row.label) || searchButton(element)));
    element.click();
    return {submittedQuery: !!submittedQuery};
  };
  globalThis.flowcraftPrepareQuery = ({index, press}) => {
    const current = inspect(index);
    const element = targets[index]?.element;
    if (!current?.row.query_input || current.row.blocked || (press && !current.row.query_filled)) return 'stale';
    element.focus({preventScroll: true});
    if (document.activeElement !== element || !inspect(index)) return 'stale';
    if (press) return element.value === query ? 'ready' : 'stale';
    element.select();
    if (document.activeElement !== element || !inspect(index) || element.selectionStart !== 0
        || element.selectionEnd !== element.value.length) return 'stale';
    // Chromium's fixed insertText edit command runs against this same focused
    // element in one browser task and emits the native editable-input event.
    document.execCommand('insertText', false, query);
    if ((modalFor() || document.body) !== root || !describe(element)?.row.query_input
        || document.activeElement !== element || element.value !== query) return 'unverified';
    globalThis.flowcraftFilledQueryControl = element;
    return 'ready';
  };
  globalThis.flowcraftChooseOption = index => {
    const current = inspect(index);
    if (!current?.choice || current.row.blocked) return false;
    const select = targets[index].element.closest('select');
    if (select.selectedIndex !== current.choice.index) {
      select.selectedIndex = current.choice.index;
      select.dispatchEvent(new Event('input', {bubbles: true}));
      select.dispatchEvent(new Event('change', {bubbles: true}));
    }
    return true;
  };

  const rows = [];
  let remaining = 12000;
  if (root) {
    const range = document.createRange();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let scanned = 0;
    while (walker.nextNode() && scanned++ < 8000) {
      const text = walker.currentNode;
      if (text.parentElement?.closest('script,style,template,noscript,[inert],[aria-hidden="true"]')
          || getComputedStyle(text.parentElement).visibility !== 'visible') continue;
      const value = clean(text.nodeValue, 2000);
      if (!value) continue;
      range.selectNodeContents(text);
      if (!onscreen(range.getBoundingClientRect())) continue;
      if (value.length >= remaining) {
        rows.push(value.slice(0, remaining));
        truncated = true;
        break;
      }
      remaining -= value.length + 1;
      rows.push(value);
    }
    truncated ||= scanned >= 8000;
  }
  const authenticationVisible = () => [...document.querySelectorAll('input[type="password"]')].some(visible);
  const scroller = document.scrollingElement;
  return {
    title: clean(document.title, 240), text: rows.join('\n'), controls, searchForms, truncated,
    ...(mode === 'live' ? {controls_truncated: controlsTruncated} : {}), ranking: observedRanking(),
    modal: modal ? {label: label(modal), role: clean(modal.getAttribute('role') || 'dialog', 32)} : null,
    scroll: {
      x: Math.round(scrollX), y: Math.round(scrollY),
      max_x: Math.max(0, (scroller?.scrollWidth || 0) - viewport.width),
      max_y: Math.max(0, (scroller?.scrollHeight || 0) - viewport.height),
    },
    authentication: authenticationVisible(),
  };
}

export function inspectTarget(index) {
  return globalThis.flowcraftObservedTarget?.(index) || null;
}

export function chooseOption(index) {
  return globalThis.flowcraftChooseOption?.(index) === true;
}

export function clickObserved(index) {
  return globalThis.flowcraftClickObserved?.(index) ?? null;
}

export function prepareQuery(args) {
  return globalThis.flowcraftPrepareQuery?.(args) ?? 'stale';
}
