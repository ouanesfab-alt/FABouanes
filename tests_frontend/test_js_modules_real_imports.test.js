/**
 * Real-import frontend unit tests (Node 20/24 compatible).
 * Directly imports ES modules from disk so node --test --experimental-test-coverage
 * reports genuine coverage on the exercised files.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

function createElementStub(tag = 'DIV') {
  const attrs = new Map();
  const classes = new Set();
  const children = [];
  const listeners = new Map();
  return {
    tagName: tag.toUpperCase(),
    id: '',
    name: '',
    type: '',
    value: '',
    textContent: '',
    innerHTML: '',
    hidden: false,
    disabled: false,
    dataset: {},
    style: {},
    children,
    classList: {
      add: (...names) => names.forEach(n => classes.add(n)),
      remove: (...names) => names.forEach(n => classes.delete(n)),
      contains: n => classes.has(n),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => attrs.has(k) ? attrs.get(k) : null,
    removeAttribute: k => attrs.delete(k),
    appendChild: child => { children.push(child); return child; },
    removeChild: child => {
      const idx = children.indexOf(child);
      if (idx >= 0) children.splice(idx, 1);
    },
    addEventListener: (name, fn) => {
      const list = listeners.get(name) || [];
      list.push(fn);
      listeners.set(name, list);
    },
    dispatchEvent: (event) => {
      for (const fn of listeners.get(event.type) || []) fn(event);
      return true;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    remove: () => {},
  };
}

const docListeners = new Map();
const elementsById = new Map();

globalThis.window = globalThis;
globalThis.window.addEventListener = (name, fn) => {
  const list = docListeners.get('win:' + name) || [];
  list.push(fn);
  docListeners.set('win:' + name, list);
};
globalThis.window.removeEventListener = (name, fn) => {
  const list = (docListeners.get('win:' + name) || []).filter(h => h !== fn);
  docListeners.set('win:' + name, list);
};
globalThis.window.dispatchEvent = (event) => {
  for (const fn of docListeners.get('win:' + event.type) || []) fn(event);
  return true;
};
globalThis.location = { origin: 'http://127.0.0.1:5000', host: '127.0.0.1:5000', hostname: '127.0.0.1', port: '5000', protocol: 'http:', pathname: '/', href: 'http://127.0.0.1:5000/' };
globalThis.document = {
  readyState: 'complete',
  activeElement: null,
  documentElement: createElementStub('html'),
  head: createElementStub('head'),
  body: createElementStub('body'),
  addEventListener: (name, fn) => {
    const list = docListeners.get(name) || [];
    list.push(fn);
    docListeners.set(name, list);
  },
  removeEventListener: (name, fn) => {
    const list = (docListeners.get(name) || []).filter(h => h !== fn);
    docListeners.set(name, list);
  },
  dispatchEvent: (event) => {
    for (const fn of docListeners.get(event.type) || []) fn(event);
    return true;
  },
  getElementById: id => elementsById.get(id) || null,
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: createElementStub,
};
globalThis.requestAnimationFrame = cb => cb();
globalThis.CustomEvent = class CustomEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.detail = init.detail;
  }
};

const forms = await import('../static/js/modules/forms.js');
const api = await import('../static/js/modules/api.js');
const instantNav = await import('../static/js/modules/instantNav.js');
const shortcuts = await import('../static/js/modules/shortcuts.js');

test('forms.js ROUND_HALF_EVEN math covers ties, negatives, spaces and invalid inputs', () => {
  assert.equal(forms.toCentsHalfEven(''), 0);
  assert.equal(forms.toCentsHalfEven('abc'), 0);
  assert.equal(forms.toCentsHalfEven('1\u202f234,56'), 123456);
  assert.equal(forms.toCentsHalfEven('1,005'), 100);
  assert.equal(forms.toCentsHalfEven('1,015'), 102);
  assert.equal(forms.toCentsHalfEven('-5,015'), -502);
  assert.equal(forms.toCentsHalfEven('5,006'), 501);
  assert.equal(forms.toCentsHalfEven('0'), 0);

  assert.equal(forms.lineTotalCents('1', '5,004') + forms.lineTotalCents('1', '5,004'), 1000);
  assert.equal(forms.lineTotalCents('2', '5,004'), 1001);
  assert.equal(forms.lineTotalCents('1', '5,005'), 500);
  assert.equal(forms.lineTotalCents('1', '5,015'), 502);
  assert.equal(forms.lineTotalCents('', '10'), 0);
  assert.equal(forms.lineTotalCents('2', 'bad'), 0);
});

test('forms.js updateClientCreditStatus handles all credit badge states', () => {
  const badge = createElementStub('div');
  const totalEl = { textContent: '10,00 DA', dataset: { totalCents: '1000' } };
  const saleType = { value: 'credit' };
  const scope = {
    querySelector: sel => ({
      '.client-credit-badge': badge,
      '#saleDocumentTotal': totalEl,
      'select[name="sale_type"]': saleType,
    }[sel] || null),
  };
  const option = { value: '1', dataset: { balance: '15.00', creditLimit: '25.00' } };
  const selectEl = { selectedOptions: [option], closest: () => scope };

  // Exactly at limit (15 + 10 = 25) -> warning, no override
  forms.updateClientCreditStatus(selectEl);
  assert.equal(badge.style.display, 'block');
  assert.match(badge.className, /alert-warning/);
  assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);

  // 1 cent over -> danger + override checkbox
  totalEl.dataset.totalCents = '1001';
  forms.updateClientCreditStatus(selectEl);
  assert.match(badge.className, /alert-danger/);
  assert.match(badge.innerHTML, /allow_overlimit/);

  // Cash sale ignores overlimit
  saleType.value = 'cash';
  forms.updateClientCreditStatus(selectEl);
  assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);

  // Unlimited with debt / advance / zero balance
  saleType.value = 'credit';
  option.dataset.creditLimit = '0';
  option.dataset.balance = '12.50';
  forms.updateClientCreditStatus(selectEl);
  assert.match(badge.className, /alert-warning/);
  assert.match(badge.innerHTML, /Plafond illimité/);

  option.dataset.balance = '-4.00';
  forms.updateClientCreditStatus(selectEl);
  assert.match(badge.className, /alert-success/);
  assert.match(badge.innerHTML, /Avance disponible/);

  option.dataset.balance = '0';
  forms.updateClientCreditStatus(selectEl);
  assert.match(badge.className, /alert-secondary/);
});

test('api.js CSRF, URL normalization, toast, fabFetch and initApiModule work reliably', async () => {
  window.fabCsrfToken = 'csrf-abc';
  assert.equal(api.getCsrfToken(), 'csrf-abc');
  const h = api.headers({ 'X-Custom': '1' });
  assert.equal(h['X-CSRFToken'], 'csrf-abc');
  assert.equal(h['Content-Type'], 'application/json');
  assert.equal(h['X-Custom'], '1');

  assert.equal(api.absoluteUrl('/operations'), 'http://127.0.0.1:5000/operations');
  assert.equal(api.absoluteUrl('http://other.local:9999/api/test'), 'http://127.0.0.1:5000/api/test');
  assert.equal(api.absoluteUrl(''), '');

  // showToast creates #toastContainer when absent and schedules dismiss cleanly
  const container = createElementStub('div');
  elementsById.set('toastContainer', container);
  api.showToast('Enregistré', 'success', { autoHide: false });
  assert.equal(container.children.length, 1);
  assert.equal(container.children[0].getAttribute('role'), 'alert');
  api.showToast('Erreur critique', 'error', { autoHide: false });
  assert.equal(container.children.length, 2);
  elementsById.delete('toastContainer');

  // fabFetch handles 200, 401 redirect, 429 and 500 JSON errors
  const origFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json({ ok: true }, { status: 200 });
    const okRes = await api.fabFetch('/api/ping');
    assert.equal(okRes.status, 200);

    globalThis.fetch = async () => new Response('', { status: 401 });
    await api.fabFetch('/api/private');
    assert.equal(window.location.href, '/login?expired=1');

    globalThis.fetch = async () => new Response('', { status: 429 });
    await assert.rejects(() => api.fabFetch('/api/rate'), /429/);

    globalThis.fetch = async () => Response.json({ message: 'Refus métier' }, { status: 422 });
    await assert.rejects(() => api.fabFetch('/api/bad'), /Refus métier/);

    globalThis.fetch = async () => {
      const err = new Error('aborted');
      err.name = 'AbortError';
      throw err;
    };
    await assert.rejects(() => api.fabFetch('/api/slow'), /timeout/);
  } finally {
    globalThis.fetch = origFetch;
  }

  api.initApiModule();
  assert.equal(window.fabApi.getCsrfToken(), 'csrf-abc');
  assert.equal(window.showToast, api.showToast);
  delete window.fabCsrfToken;
});

test('instantNav.js manages AbortController, chart cleanup and lifecycle events', () => {
  let destroyed = 0;
  window.destroyDashboardCharts = () => { destroyed++; };
  window.kpiChartInstance = { destroy: () => { destroyed++; } };
  window.reportChartInstances = { a: { destroy: () => { destroyed++; } } };

  const sig1 = instantNav.getNavSignal();
  assert.equal(sig1.aborted, false);
  instantNav.abortPreviousPage();
  assert.equal(sig1.aborted, true);
  assert.equal(instantNav.getNavSignal().aborted, false);

  instantNav.destroyAllCharts();
  assert.equal(destroyed, 3);
  assert.equal(window.kpiChartInstance, null);

  let seenUrl = null;
  const onLoad = e => { seenUrl = e.detail.url; };
  document.addEventListener('fab:page-loaded', onLoad);
  instantNav.notifyPageLoaded({ url: '/operations' });
  document.removeEventListener('fab:page-loaded', onLoad);
  assert.equal(seenUrl, '/operations');

  instantNav.prefetch('/logout');
  instantNav.prefetch('/operations/sales/new');
  instantNav.prefetch('https://external.example.com/page');
  assert.equal(document.head.children.length, 0);
  instantNav.prefetch('/operations?type=payment');
  assert.equal(document.head.children.length, 1);

  instantNav.initInstantNavModule();
  instantNav.destroyInstantNavModule();
});

test('shortcuts.js binds Ctrl+K, Ctrl+J, Ctrl+N, F2 and Ctrl+B safely', () => {
  docListeners.clear();
  shortcuts.initShortcutsModule();
  const handlers = docListeners.get('keydown') || [];
  assert.ok(handlers.length >= 1);

  let searched = false;
  window.openSearch = () => { searched = true; };
  let prevented = false;
  const fire = (key, extra = {}) => {
    prevented = false;
    handlers[0]({ key, ctrlKey: false, metaKey: false, shiftKey: false, defaultPrevented: false, preventDefault: () => { prevented = true; }, ...extra });
  };

  fire('k', { ctrlKey: true });
  assert.equal(searched, true);
  assert.equal(prevented, true);

  let focused = false;
  const chatInput = { focus: () => { focused = true; }, scrollIntoView: () => {} };
  elementsById.set('fabChatInput', chatInput);
  fire('j', { ctrlKey: true });
  assert.equal(focused, true);
  elementsById.delete('fabChatInput');

  fire('n', { ctrlKey: true });
  assert.equal(window.location.href, '/operations/sales/new');

  fire('b', { ctrlKey: true });
  assert.equal(window.location.href, '/bons');

  // F2 focuses client selector
  let f2Focused = false;
  elementsById.set('clientSelect', { focus: () => { f2Focused = true; }, scrollIntoView: () => {} });
  fire('F2');
  assert.equal(f2Focused, true);
  elementsById.delete('clientSelect');

  // F1 opens shortcuts modal if bootstrap exists
  let modalShown = false;
  elementsById.set('shortcutsModal', {});
  window.bootstrap = { Modal: { getOrCreateInstance: () => ({ show: () => { modalShown = true; } }) } };
  fire('F1');
  assert.equal(modalShown, true);
  delete window.bootstrap;
  elementsById.delete('shortcutsModal');

  delete window.openSearch;
});
