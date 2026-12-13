// Parse fetched documents in an owned, offline browser. Network access belongs to the Python broker.
import { chromium } from '../frontend/node_modules/playwright/index.mjs';
import readline from 'node:readline';

const input = readline.createInterface({input: process.stdin, crlfDelay: Infinity});
let busy = false;
let launching;
let page;
let closing;

function closeBrowser() {
  closing ??= Promise.resolve().then(async () => {
    const browser = await launching?.catch(() => null);
    const confirmed = !browser || await browser.close().then(() => !browser.isConnected(), () => false);
    input.close();
    process.stdout.write(JSON.stringify({cleanup_confirmed: confirmed}) + '\n', () => process.exit(confirmed ? 0 : 1));
  });
  return closing;
}

async function run({markup, url, offset, limit, interaction}) {
  try {
    if (!page) {
      launching = chromium.launch({channel: 'msedge', headless: true, chromiumSandbox: true, timeout: 5000});
      const browser = await launching;
      if (closing) return;
      const context = await browser.newContext({javaScriptEnabled: false, serviceWorkers: 'block', acceptDownloads: false});
      await context.route('**/*', route => route.abort('blockedbyclient'));
      page = await context.newPage();
      await page.setContent('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'">',
                            {waitUntil: 'domcontentloaded', timeout: 5000});
    }
    const result = await page.evaluate(({markup, url, offset, limit, interaction}) => {
      const document = new DOMParser().parseFromString(markup, 'text/html');
      for (const element of document.querySelectorAll('script,style,template,noscript,svg,iframe,object,[hidden]')) {
        element.remove();
      }
      const links = [];
      const seen = new Set();
      let linkBudget = 6000;
      const clip = (value, units) => value.slice(0, units).replace(/[\uD800-\uDBFF]$/u, '');
      for (const link of document.querySelectorAll('a[href]')) {
        try {
          const target = new URL(link.getAttribute('href'), url);
          const text = clip(link.textContent.trim(), 160);
          const cost = target.href.length + 4 * Array.from(text).length;
          if (target.protocol !== 'https:' || target.href.length > 2048 || !text || seen.has(target.href)
              || cost > linkBudget) continue;
          seen.add(target.href);
          linkBudget -= cost;
          links.push({text, url: target.href});
          if (links.length === 16) break;
        } catch {}
      }
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const parts = [];
      while (walker.nextNode()) {
        const item = walker.currentNode.nodeValue.trim();
        if (item) parts.push(item);
      }
      const text = Array.from(parts.join('\n').replace(/[^\S\n]+/g, ' '));
      const controls = {};
      if (interaction?.filter_name) {
        const candidates = [];
        for (const select of document.querySelectorAll('select[name]')) {
          const form = select.form;
          if (!form || select.multiple || select.matches(':disabled') || select.closest('[aria-hidden="true"]')) continue;
          const names = interaction.value_only ? [select.name] : [select.name, select.getAttribute('aria-label'),
            ...Array.from(select.labels, label => label.textContent.trim())];
          if (!names.includes(interaction.filter_name) || select.name.length > 240) continue;
          const options = Array.from(select.options).filter(option => !option.matches(':disabled'));
          let matches = options.filter(option => option.value === interaction.filter_value);
          if (!matches.length && !interaction.value_only) {
            matches = options.filter(option => option.label.trim() === interaction.filter_value);
          }
          if (matches.length !== 1 || matches[0].value.length > 240) continue;
          const option = matches[0];
          let href = null;
          if (!interaction.value_only && (form.getAttribute('method') || 'get').trim().toLowerCase() === 'get') {
            try {
              const target = new URL(form.getAttribute('action') || url, url);
              const params = new URLSearchParams();
              let supported = true;
              for (const control of form.elements) {
                if (!control.name || control.matches(':disabled') || ['BUTTON', 'FIELDSET', 'OUTPUT'].includes(control.tagName)
                    || (control.tagName === 'INPUT' && ['submit', 'image', 'reset', 'button'].includes(control.type))) continue;
                let value;
                if (control === select) value = option.value;
                else if (control.tagName === 'SELECT' && !control.multiple) {
                  const selected = control.selectedOptions[0];
                  if (!selected || selected.matches(':disabled')) continue;
                  value = selected.value;
                } else if (control.tagName === 'INPUT' && control.type === 'hidden') value = control.value;
                if (value === undefined || control.name.length > 240 || value.length > 240 || params.has(control.name)
                    || /^_method$/i.test(control.name) || params.size === 24) {
                  supported = false;
                  break;
                }
                params.set(control.name, value);
              }
              target.search = params.toString();
              target.hash = '';
              if (supported && params.has(select.name) && target.protocol === 'https:' && target.href.length <= 2048) {
                href = target.href;
              }
            } catch {}
          }
          candidates.push({field: select.name, value: option.value, label: option.label.trim().slice(0, 160),
                           selected: select.value === option.value, href});
          if (candidates.length > 1) break;
        }
        controls.filter = candidates.length === 1 ? candidates[0] : null;
      }
      if (interaction?.need_next) {
        const declared = new Set();
        const labelled = new Set();
        for (const link of document.querySelectorAll('a[href], link[rel~=next][href]')) {
          if (link.hasAttribute('download') || link.getAttribute('aria-disabled') === 'true'
              || link.closest('[aria-hidden="true"]')) continue;
          try {
            const target = new URL(link.getAttribute('href'), url);
            target.hash = '';
            if (target.protocol !== 'https:' || target.href.length > 2048 || target.href === url) continue;
            if (link.rel.toLowerCase().split(/\s+/).includes('next')) declared.add(target.href);
            else if (['next', 'next page', '下一页'].includes((link.getAttribute('aria-label') || link.textContent).trim().toLowerCase())) {
              labelled.add(target.href);
            }
          } catch {}
        }
        const choices = declared.size ? declared : labelled;
        controls.next_page = choices.size === 1 ? choices.values().next().value : null;
      }
      return {title: clip(document.title.trim(), 240), text: text.slice(offset, offset + limit).join(''),
              length: text.length, links, ...controls};
    }, {markup, url, offset, limit, interaction});
    if (!closing) process.stdout.write(JSON.stringify({page: result}) + '\n');
  } catch {
    if (!closing) process.stdout.write('{"error":true}\n');
  } finally {
    busy = false;
  }
}

input.on('line', line => {
  try {
    const request = JSON.parse(line);
    if (request.close || busy || closing) {
      void closeBrowser();
      return;
    }
    busy = true;
    void run(request);
  } catch {
    void closeBrowser();
  }
});
input.on('close', () => { void closeBrowser(); });
