/**
 * Extended real-import coverage tests for frontend ES modules (Node 20/24 compatible).
 * Exercises genuine code paths on disk toward the 95% real JS coverage target.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

function createClassList() {
  const set = new Set();
  return {
    add: (...names) => names.forEach(n => { if (n) set.add(n); }),
    remove: (...names) => names.forEach(n => set.delete(n)),
    toggle: (n, force) => {
      const next = force === undefined ? !set.has(n) : Boolean(force);
      if (next) set.add(n); else set.delete(n);
      return next;
    },
    contains: n => set.has(n),
    get value() { return [...set].join(' '); },
  };
}

function makeStyle() {
  const props = new Map();
  return {
    cssText: '',
    transition: '',
    opacity: '',
    transform: '',
    display: '',
    width: '',
    height: '',
    left: '',
    top: '',
    marginTop: '',
    zIndex: '',
    borderRadius: '',
    backgroundColor: '',
    color: '',
    borderLeft: '',
    minWidth: '',
    maxWidth: '',
    boxShadow: '',
    cursor: '',
    pointerEvents: '',
    setProperty: (k, v) => props.set(k, String(v)),
    getPropertyValue: k => props.get(k) || '',
  };
}

function createEl(tag = 'DIV', opts = {}) {
  const attrs = new Map();
  const listeners = new Map();
  const children = [];
  const classList = createClassList();
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    name: opts.name || '',
    type: opts.type || '',
    value: opts.value || '',
    href: opts.href || '',
    method: opts.method || '',
    target: opts.target || '',
    textContent: opts.textContent || '',
    innerHTML: '',
    hidden: Boolean(opts.hidden),
    disabled: Boolean(opts.disabled),
    isConnected: true,
    parentNode: null,
    dataset: { ...(opts.dataset || {}) },
    style: makeStyle(),
    children,
    classList,
    get className() { return classList.value; },
    set className(val) {
      String(val || '').split(/\s+/).filter(Boolean).forEach(c => classList.add(c));
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
      if (k === 'id') el.id = String(v);
      if (k === 'href') el.href = String(v);
    },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    hasAttribute(k) { return attrs.has(k); },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(child) {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = children.indexOf(child);
      if (idx >= 0) {
        children.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    },
    remove() {
      el.isConnected = false;
      if (el.parentNode) el.parentNode.removeChild(el);
    },
    contains(other) {
      return other === el || children.some(c => c === other || (c.contains && c.contains(other)));
    },
    addEventListener(name, fn, _opts) {
      const list = listeners.get(name) || [];
      list.push(fn);
      listeners.set(name, list);
    },
    removeEventListener(name, fn) {
      const list = (listeners.get(name) || []).filter(f => f !== fn);
      listeners.set(name, list);
    },
    dispatchEvent(event) {
      const list = [...(listeners.get(event.type) || [])];
      for (const fn of list) fn(event);
      return !event.defaultPrevented;
    },
    matches(sel) {
      return sel.split(',').some(part => {
        const s = part.trim();
        if (!s) return false;
        if (s.startsWith('#')) return el.id === s.slice(1);
        if (s.startsWith('.')) return el.classList.contains(s.slice(1));
        if (s === 'a') return el.tagName === 'A';
        if (s === 'button') return el.tagName === 'BUTTON';
        if (s === 'form') return el.tagName === 'FORM';
        if (s === '[data-confirm]') return el.hasAttribute('data-confirm');
        if (s === 'select[name="client_id"]') return el.tagName === 'SELECT' && el.name === 'client_id';
        if (s === 'select[name="sale_type"]') return el.tagName === 'SELECT' && el.name === 'sale_type';
        if (s === 'input[type="submit"]') return el.tagName === 'INPUT' && el.type === 'submit';
        if (s === 'button[type="submit"]') return el.tagName === 'BUTTON' && el.type === 'submit';
        return el.tagName.toLowerCase() === s.toLowerCase();
      });
    },
    closest: opts.closest || (sel => (el.matches(sel) ? el : null)),
    querySelector: opts.querySelector || (() => null),
    querySelectorAll: opts.querySelectorAll || (() => []),
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 100, height: 40 }),
    focus() { el._focused = true; },
    click() { el._clicked = true; },
    scrollIntoView() { el._scrolled = true; },
    requestSubmit() { el._submitted = true; },
    ...opts.extra,
  };
  return el;
}

const docListeners = new Map();
const winListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const queryAllMap = new Map();
const storageMap = new Map();
let storageThrows = false;
const activeTimers = [];
const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;
const realSetInterval = globalThis.setInterval;
const pendingTimeouts = [];

globalThis.setTimeout = (fn, ms = 0) => {
  const id = { fn, ms, cleared: false };
  pendingTimeouts.push(id);
  return id;
};
globalThis.clearTimeout = (id) => {
  if (id && typeof id === 'object') id.cleared = true;
};
globalThis.setInterval = (fn, ms = 0) => {
  const id = { fn, ms, cleared: false };
  activeTimers.push(id);
  return id;
};
globalThis.clearInterval = (id) => {
  if (id && typeof id === 'object') id.cleared = true;
};

function flushTimeouts() {
  const items = pendingTimeouts.splice(0, pendingTimeouts.length);
  for (const item of items) {
    if (!item.cleared && typeof item.fn === 'function') item.fn();
  }
}

function resetEnv() {
  docListeners.clear();
  winListeners.clear();
  elementsById.clear();
  queryMap.clear();
  queryAllMap.clear();
  storageMap.clear();
  pendingTimeouts.length = 0;
  storageThrows = false;
  globalThis.document.documentElement = createEl('html');
  globalThis.document.head = createEl('head');
  globalThis.document.body = createEl('body');
  globalThis.document.activeElement = null;
  globalThis.document.readyState = 'complete';
  globalThis.location.href = 'http://127.0.0.1:5000/';
  globalThis.location.hostname = '127.0.0.1';
  globalThis.location.host = '127.0.0.1:5000';
  globalThis.location.origin = 'http://127.0.0.1:5000';
  globalThis.location.protocol = 'http:';
  globalThis.location.port = '5000';
  globalThis.location.pathname = '/';
  globalThis.location.search = '';
  globalThis.location._reloaded = false;
  globalThis.location._replaced = null;
  globalThis.window.playSuccessSound = undefined;
  globalThis.window.playErrorSound = undefined;
  globalThis.window.playClickSound = undefined;
  globalThis.window.bootstrap = undefined;
  globalThis.window.confirm = () => true;
  globalThis.window.destroyDashboardCharts = undefined;
  globalThis.window.kpiChartInstance = null;
  globalThis.window.reportChartInstances = undefined;
  globalThis.window.Chart = undefined;
  globalThis.window.fabApi = undefined;
  globalThis.window.getLocalDateISO = undefined;
}

globalThis.window = globalThis;
globalThis.location = {
  origin: 'http://127.0.0.1:5000',
  host: '127.0.0.1:5000',
  hostname: '127.0.0.1',
  port: '5000',
  protocol: 'http:',
  pathname: '/',
  search: '',
  href: 'http://127.0.0.1:5000/',
  reload() { this._reloaded = true; },
  replace(u) { this._replaced = u; },
};
globalThis.window.addEventListener = (name, fn) => {
  const list = winListeners.get(name) || [];
  list.push(fn);
  winListeners.set(name, list);
};
globalThis.window.removeEventListener = (name, fn) => {
  winListeners.set(name, (winListeners.get(name) || []).filter(h => h !== fn));
};
globalThis.window.dispatchEvent = (event) => {
  for (const fn of [...(winListeners.get(event.type) || [])]) fn(event);
  return true;
};

globalThis.document = {
  readyState: 'complete',
  activeElement: null,
  documentElement: createEl('html'),
  head: createEl('head'),
  body: createEl('body'),
  addEventListener: (name, fn) => {
    const list = docListeners.get(name) || [];
    list.push(fn);
    docListeners.set(name, list);
  },
  removeEventListener: (name, fn) => {
    docListeners.set(name, (docListeners.get(name) || []).filter(h => h !== fn));
  },
  dispatchEvent: (event) => {
    for (const fn of [...(docListeners.get(event.type) || [])]) fn(event);
    return !event.defaultPrevented;
  },
  getElementById: id => elementsById.get(id) || null,
  querySelector: sel => queryMap.get(sel) || null,
  querySelectorAll: sel => queryAllMap.get(sel) || [],
  createElement: tag => createEl(tag),
};

globalThis.localStorage = {
  getItem: k => { if (storageThrows) throw new Error('blocked'); return storageMap.has(k) ? storageMap.get(k) : null; },
  setItem: (k, v) => { if (storageThrows) throw new Error('blocked'); storageMap.set(k, String(v)); },
  removeItem: k => { if (storageThrows) throw new Error('blocked'); storageMap.delete(k); },
};

Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: {
    userAgent: 'Mozilla/5.0 (Windows NT 10.0)',
    vibrate: () => true,
    serviceWorker: undefined,
  },
});

globalThis.requestAnimationFrame = cb => cb();
globalThis.CustomEvent = class CustomEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.detail = init.detail;
  }
};

function makeEvent(type, extra = {}) {
  return {
    type,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this._stopped = true; },
    stopImmediatePropagation() { this._stoppedImm = true; },
    ...extra,
  };
}

class FakeAudioParam {
  setValueAtTime() {}
  exponentialRampToValueAtTime() {}
}
class FakeAudioNode {
  constructor() {
    this.frequency = new FakeAudioParam();
    this.gain = new FakeAudioParam();
    this.type = '';
  }
  connect() {}
  start() {}
  stop() {}
}
class FakeAudioContext {
  constructor() { this.currentTime = 0; this.state = 'suspended'; this.destination = {}; }
  createOscillator() { return new FakeAudioNode(); }
  createGain() { return new FakeAudioNode(); }
  createBiquadFilter() { return new FakeAudioNode(); }
  resume() { this.state = 'running'; return Promise.resolve(); }
}
globalThis.AudioContext = FakeAudioContext;

// Import real ES modules from disk
const mobileShell = await import('../static/js/modules/mobileShell.js');
const notifications = await import('../static/js/modules/notifications.js');
const ripple = await import('../static/js/modules/ripple.js');
const theme = await import('../static/js/modules/theme.js');
const audio = await import('../static/js/modules/audio.js');
const api = await import('../static/js/modules/api.js');
const forms = await import('../static/js/modules/forms.js');
const instantNav = await import('../static/js/modules/instantNav.js');
const shortcuts = await import('../static/js/modules/shortcuts.js');

test('mobileShell.js adds return pill only for Android mobile shell on LAN host', () => {
  resetEnv();
  navigator.userAgent = 'Mozilla/5.0 (Linux; Android 14)';
  storageMap.set('fab_mobile_shell', '1');
  globalThis.location.hostname = '192.168.1.10';
  mobileShell.initMobileShellModule();
  assert.equal(document.documentElement.classList.contains('fab-mobile-shell'), true);
  assert.equal(document.body.children.length, 1);
  assert.equal(document.body.children[0].href, '/mobile-connect');

  queryMap.set('.fab-mobile-return', document.body.children[0]);
  mobileShell.initMobileShellModule();
  assert.equal(document.body.children.length, 1);

  storageThrows = true;
  assert.doesNotThrow(() => mobileShell.initMobileShellModule());
});

test('notifications.js handles banner, offline/online, reload and SW lifecycle', async () => {
  resetEnv();
  const banner = createEl('div', { id: 'pwaBanner' });
  const text = createEl('span', { id: 'pwaBannerText' });
  const reloadBtn = createEl('button', { id: 'pwaReload' });
  const dismissBtn = createEl('button', { id: 'pwaDismiss' });
  elementsById.set('pwaBanner', banner);
  elementsById.set('pwaBannerText', text);
  elementsById.set('pwaReload', reloadBtn);
  elementsById.set('pwaDismiss', dismissBtn);

  let regUpdateCb = null;
  let workerStateCb = null;
  let controllerCb = null;
  const waitingWorker = { posted: null, postMessage(m) { this.posted = m; } };
  const installingWorker = {
    state: 'installing',
    addEventListener(n, fn) { if (n === 'statechange') workerStateCb = fn; },
  };
  navigator.serviceWorker = {
    controller: {},
    register: () => Promise.resolve({
      waiting: waitingWorker,
      installing: installingWorker,
      addEventListener(n, fn) { if (n === 'updatefound') regUpdateCb = fn; },
    }),
    addEventListener(n, fn) { if (n === 'controllerchange') controllerCb = fn; },
  };

  notifications.initNotificationsModule();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(banner.classList.contains('show'), true);

  reloadBtn.dispatchEvent(makeEvent('click'));
  reloadBtn.dispatchEvent(makeEvent('click'));
  assert.deepEqual(waitingWorker.posted, { type: 'SKIP_WAITING' });
  controllerCb();
  assert.equal(globalThis.location._reloaded, true);

  regUpdateCb();
  installingWorker.state = 'installed';
  workerStateCb();
  assert.equal(banner.classList.contains('show'), true);

  dismissBtn.dispatchEvent(makeEvent('click'));
  assert.equal(banner.classList.contains('show'), false);
  window.dispatchEvent(makeEvent('offline'));
  assert.equal(banner.classList.contains('show'), true);
  window.dispatchEvent(makeEvent('online'));
  assert.equal(banner.classList.contains('show'), false);

  resetEnv();
  const r2 = createEl('button', { id: 'pwaReload' });
  elementsById.set('pwaReload', r2);
  navigator.serviceWorker = { register: () => Promise.reject(new Error('offline')) };
  notifications.initNotificationsModule();
  r2.dispatchEvent(makeEvent('click'));
  assert.equal(globalThis.location._reloaded, true);
  await Promise.resolve();
});

test('ripple.js handles mousedown, touchstart vibrate, synthetic click guard and cleanup', () => {
  resetEnv();
  const btn = createEl('button', { id: 'rb' });
  btn.classList.add('btn');
  ripple.initRippleModule();
  ripple.initRippleModule();

  const plain = createEl('div');
  document.dispatchEvent(makeEvent('mousedown', { target: plain, clientX: 5, clientY: 5 }));
  assert.equal(plain.children.length, 0);

  document.dispatchEvent(makeEvent('touchstart', { target: btn, touches: [{ clientX: 25, clientY: 30 }] }));
  assert.equal(btn.children.length, 1);

  document.dispatchEvent(makeEvent('mousedown', { target: btn, clientX: 20, clientY: 20 }));
  assert.equal(btn.children.length, 1);

  flushTimeouts();
  assert.equal(btn.children.length, 0);
});

test('theme.js covers apply helpers, storage errors and delegated clicks', () => {
  resetEnv();
  const meta = createEl('meta');
  const navIcon = createEl('i', { id: 'themeToggleIcon' });
  const sideBtn = createEl('button', { id: 'sideNavToggle' });
  const themeBtn = createEl('button', { dataset: { themeValue: 'windows-dark' } });
  const fontBtn = createEl('button', { dataset: { font: 'jakarta' } });
  const navBtn = createEl('button', { dataset: { navLayout: 'vertical' } });
  const perfBtn = createEl('button', { dataset: { perfMode: 'luxe' } });
  const navToggle = createEl('button', { id: 'themeToggleBtnNavbar' });

  queryMap.set('meta[name="theme-color"]', meta);
  elementsById.set('themeToggleIcon', navIcon);
  elementsById.set('sideNavToggle', sideBtn);
  queryAllMap.set('.js-theme', [themeBtn]);
  queryAllMap.set('.js-font', [fontBtn]);
  queryAllMap.set('.js-nav-layout', [navBtn]);
  queryAllMap.set('.js-perf-mode', [perfBtn]);

  globalThis.location.search = '?mobile_shell=1';
  theme.initThemeModule();
  assert.equal(storageMap.get('fab_mobile_shell'), '1');

  const sideBtn2 = createEl('button', { id: 'sideNavToggle' });
  elementsById.set('sideNavToggle', sideBtn2);
  globalThis.location.search = '?mobile_shell=0';
  theme.initThemeModule();
  assert.equal(storageMap.has('fab_mobile_shell'), false);

  assert.equal(theme.applyTheme('invalid'), 'light');
  assert.equal(theme.applyTheme('dark', { animate: true }), 'dark');
  assert.equal(document.documentElement.classList.contains('theme-changing'), true);
  flushTimeouts();
  assert.equal(document.documentElement.classList.contains('theme-changing'), false);

  assert.equal(theme.applyFont('invalid'), 'system');
  assert.equal(theme.applyFont('jakarta', { animate: true }), 'jakarta');
  flushTimeouts();

  assert.equal(theme.applyNavLayout('vertical'), 'vertical');
  assert.equal(theme.applyNavLayout('unknown'), 'horizontal');
  assert.equal(theme.applyPerfMode('perf'), 'perf');
  assert.equal(theme.applyPerfMode('unknown'), 'balanced');

  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: s => s === '#themeToggleBtnNavbar' ? navToggle : null }) }));
  assert.equal(storageMap.get('fab_theme'), 'dark');
  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: s => s === '.js-theme' ? themeBtn : null }) }));
  assert.equal(storageMap.get('fab_theme'), 'windows-dark');
  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: s => s === '.js-font' ? fontBtn : null }) }));
  assert.equal(storageMap.get('fab_font'), 'jakarta');
  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: s => s === '.js-nav-layout' ? navBtn : null }) }));
  assert.equal(storageMap.get('fab_nav_layout'), 'vertical');
  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: s => s === '.js-perf-mode' ? perfBtn : null }) }));
  assert.equal(storageMap.get('fab_perf_mode'), 'luxe');

  sideBtn2.dispatchEvent(makeEvent('click'));
  assert.equal(theme.navHidden(), true);

  storageThrows = true;
  assert.doesNotThrow(() => theme.initThemeModule());
});

test('audio.js covers toggle, UI sync, click styles, success and error chimes', () => {
  resetEnv();
  const icon = createEl('i', { id: 'audioToggleIcon' });
  const btn = createEl('button', { id: 'audioToggleBtnNavbar' });
  elementsById.set('audioToggleIcon', icon);
  elementsById.set('audioToggleBtnNavbar', btn);

  audio.initAudioModule();
  assert.equal(icon.className.includes('bi-volume-up-fill'), true);

  window.playSuccessSound();
  window.playErrorSound();
  window.playClickSound('crisp');
  window.playClickSound('warning');
  window.playClickSound('soft');

  btn.dispatchEvent(makeEvent('click'));
  assert.equal(icon.className.includes('bi-volume-mute-fill'), true);
  window.playSuccessSound();
  window.playErrorSound();
  window.playClickSound('soft');

  window.toggleFabAudio();
  assert.equal(icon.className.includes('bi-volume-up-fill'), true);

  const primaryBtn = createEl('button'); primaryBtn.classList.add('btn-primary');
  const dangerBtn = createEl('button'); dangerBtn.classList.add('btn-danger');
  const plainBtn = createEl('button');
  document.dispatchEvent(makeEvent('click', { target: primaryBtn }));
  document.dispatchEvent(makeEvent('click', { target: dangerBtn }));
  document.dispatchEvent(makeEvent('click', { target: plainBtn }));
});

test('forms.js covers initFormsModule, submit guard, confirm, shortcuts and reset', () => {
  resetEnv();
  const meta = createEl('meta');
  meta.setAttribute('content', 'csrf-xyz');
  queryMap.set('meta[name="csrf-token"]', meta);

  const submitBtn = createEl('button', { type: 'submit', textContent: 'Save' });
  submitBtn.innerHTML = 'Save';
  const postForm = createEl('form', {
    method: 'POST',
    querySelector: sel => sel.includes('csrf_token') ? null : sel.includes('submit') ? submitBtn : null,
  });
  const dateEmpty = createEl('input', { type: 'date', value: '', closest: () => postForm });
  const dateNoAuto = createEl('input', { type: 'date', value: '', dataset: { noAutoDate: '1' } });
  const dateGet = createEl('input', { type: 'date', value: '', closest: () => createEl('form', { method: 'GET' }) });
  const clientSelect = createEl('select', {
    name: 'client_id',
    value: '1',
    closest: () => postForm,
    extra: { selectedOptions: [{ value: '1', dataset: { creditLimit: '100', balance: '10' } }] },
  });
  const badge = createEl('div', { id: 'clientCreditBadge' });
  elementsById.set('clientCreditBadge', badge);

  queryAllMap.set('form[method="post"],form[method="POST"]', [postForm]);
  queryAllMap.set('input[type="date"]', [dateEmpty, dateNoAuto, dateGet]);
  queryAllMap.set('select[name="client_id"]', [clientSelect]);
  queryAllMap.set('button.is-loading, input.is-loading', [submitBtn]);
  queryAllMap.set('form[data-submitting="true"]', [postForm]);

  forms.initFormsModule();
  assert.equal(postForm.children.length, 1);
  assert.ok(dateEmpty.value.match(/^\d{4}-\d{2}-\d{2}$/));
  assert.equal(dateNoAuto.value, '');
  assert.equal(dateGet.value, '');

  document.dispatchEvent(makeEvent('submit', { target: postForm }));
  assert.equal(postForm.dataset.submitting, 'true');
  const dupEv = makeEvent('submit', { target: postForm });
  document.dispatchEvent(dupEv);
  assert.equal(dupEv.defaultPrevented, true);
  flushTimeouts();
  assert.equal(postForm.dataset.submitting, 'false');
  assert.equal(submitBtn.disabled, false);

  document.dispatchEvent(makeEvent('fab:sale-total', { target: createEl('strong', { closest: () => postForm }) }));
  document.dispatchEvent(makeEvent('change', { target: clientSelect }));

  globalThis.window.confirm = () => false;
  const confirmEl = createEl('button');
  confirmEl.setAttribute('data-confirm', 'Supprimer ?');
  const confEv = makeEvent('click', { target: confirmEl });
  document.dispatchEvent(confEv);
  assert.equal(confEv.defaultPrevented, true);

  const qtyInput = createEl('input');
  const priceInput = createEl('input');
  const nextSelect = createEl('select');
  const row = createEl('div', {
    querySelector: sel => sel.includes('qty') ? qtyInput : sel.includes('price') ? priceInput : nextSelect,
  });
  row.classList.add('doc-line-card');
  const itemEl = createEl('select', { closest: () => row }); itemEl.classList.add('sale-item');
  const qtyEl = createEl('input', { closest: () => row }); qtyEl.classList.add('sale-qty');
  const priceEl = createEl('input', { closest: () => row }); priceEl.classList.add('sale-price');
  const addSaleBtn = createEl('button', { id: 'addSaleLine' });
  const saleLines = createEl('div', { id: 'saleLines', querySelectorAll: () => [row] });
  elementsById.set('addSaleLine', addSaleBtn);
  elementsById.set('saleLines', saleLines);

  document.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: itemEl }));
  assert.equal(qtyInput._focused, true);
  document.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: qtyEl }));
  assert.equal(priceInput._focused, true);
  document.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: priceEl }));
  assert.equal(addSaleBtn._clicked, true);
  flushTimeouts();
  assert.equal(nextSelect._focused, true);

  window.dispatchEvent(makeEvent('pageshow'));
  assert.equal(postForm.dataset.submitting, 'false');
});

test('instantNav.js covers progress bar, prefetch filters, charts cleanup and listeners', async () => {
  resetEnv();
  const chartA = { destroy() { this.destroyed = true; } };
  const chartB = { destroy() { this.destroyed = true; } };
  globalThis.window.destroyDashboardCharts = () => { globalThis.window._dashDestroyed = true; };
  globalThis.window.kpiChartInstance = chartA;
  globalThis.window.reportChartInstances = { b: chartB };
  globalThis.window.Chart = { instances: { c: { destroy() {} } } };

  instantNav.destroyAllCharts();
  assert.equal(globalThis.window._dashDestroyed, true);
  assert.equal(chartA.destroyed, true);
  assert.equal(chartB.destroyed, true);

  instantNav.triggerRainbowProgressBar();
  flushTimeouts();
  instantNav.prefetch('');
  instantNav.prefetch('#anchor');
  instantNav.prefetch('/logout');
  instantNav.prefetch('/operations/new');
  instantNav.prefetch('https://external.example/page');
  instantNav.prefetch('http://127.0.0.1:5000/contacts');
  assert.equal(document.head.children.length, 1);

  instantNav.initInstantNavModule();
  const link = createEl('a', { href: 'http://127.0.0.1:5000/catalog', closest: s => s === 'a' ? link : null });
  link.setAttribute('href', '/catalog');
  document.dispatchEvent(makeEvent('mouseover', { target: link }));
  document.dispatchEvent(makeEvent('mouseout', { target: link, relatedTarget: null }));
  document.dispatchEvent(makeEvent('touchstart', { target: link }));
  document.dispatchEvent(makeEvent('click', { target: link }));
  flushTimeouts();

  await instantNav.navigateTo('/reports', false);
  assert.equal(globalThis.location._replaced, '/reports');

  instantNav.destroyInstantNavModule();
});

test('shortcuts.js covers fallback search, Ctrl+Shift+F, Ctrl+S submit and quick_add 1-3', () => {
  resetEnv();
  const searchBtn = createEl('button', { id: 'globalSearchBtn' });
  elementsById.set('globalSearchBtn', searchBtn);
  globalThis.window.openSearch = undefined;
  shortcuts.initShortcutsModule();

  document.dispatchEvent(makeEvent('keydown', { key: 'k', ctrlKey: true }));
  assert.equal(searchBtn._clicked, true);

  searchBtn._clicked = false;
  document.dispatchEvent(makeEvent('keydown', { key: 'F', ctrlKey: true, shiftKey: true }));
  assert.equal(searchBtn._clicked, true);

  const submitBtn = createEl('button', { type: 'submit' });
  const form = createEl('form', {
    extra: { offsetParent: {} },
    querySelector: () => submitBtn,
  });
  queryAllMap.set('form', [form]);
  document.dispatchEvent(makeEvent('keydown', { key: 's', ctrlKey: true }));
  assert.equal(submitBtn._clicked, true);

  const cards = [createEl('div'), createEl('div'), createEl('div')];
  queryAllMap.set('.qa-card', cards);
  document.dispatchEvent(makeEvent('keydown', { key: '2' }));
  assert.equal(cards[1]._clicked, true);
});

test('api.js covers cross-origin URL, sound feedback, Bootstrap toast and dismiss', () => {
  resetEnv();
  assert.equal(api.absoluteUrl(''), '');
  assert.equal(api.absoluteUrl('https://other.host:9999/api/x'), 'http://127.0.0.1:5000/api/x');
  assert.equal(api.absoluteUrl('not a url ://'), 'not a url ://');

  const sounds = [];
  globalThis.window.playSuccessSound = () => sounds.push('ok');
  globalThis.window.playErrorSound = () => sounds.push('err');
  globalThis.window.playClickSound = s => sounds.push(s);

  let bsHidden = false;
  globalThis.window.bootstrap = {
    Toast: class FakeToast {
      show() {}
      hide() { bsHidden = true; }
    },
  };

  api.showToast('Succès', 'success', { duration: 100 });
  api.showToast('Erreur', 'error', { duration: 100 });
  api.showToast('Alerte', 'warning', { duration: 100 });
  assert.deepEqual(sounds, ['ok', 'err', 'warning']);

  flushTimeouts();
  assert.equal(bsHidden, true);

  const toastEl = createEl('div');
  const closeBtn = createEl('button');
  toastEl.querySelector = () => closeBtn;
  api.scheduleToastDismiss(toastEl, null, 0);
  closeBtn.dispatchEvent(makeEvent('click'));
  assert.equal(toastEl.isConnected, false);
});

test('dashboard-fonts.js loads palette, rotates on click and reacts to lifecycle', async () => {
  resetEnv();
  const brand = createEl('span');
  brand.classList.add('nav-brand-title');
  queryAllMap.set('.nav-brand-title, .fab-logo-text-main', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title, .page-title-main', [brand]);
  queryAllMap.set('.nav-brand-title, .nav-brand-text, .fab-logo-text-main', [brand]);

  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      fonts: [{ name: 'A', stack: 'Arial, sans-serif' }, { name: 'B', stack: 'Georgia, serif' }],
      colors: ['#111111', '#222222'],
    }),
  });

  await import('../static/js/modules/dashboard-fonts.js');
  await new Promise(r => realSetTimeout(r, 20));
  flushTimeouts();

  document.dispatchEvent(makeEvent('click', { target: createEl('span', { closest: () => brand }) }));
  flushTimeouts();
  document.dispatchEvent(makeEvent('fab:page-loaded'));
  flushTimeouts();
  assert.ok(brand.style.getPropertyValue('font-family'));
});

test.after(() => {
  globalThis.setTimeout = realSetTimeout;
  globalThis.clearTimeout = realClearTimeout;
  globalThis.setInterval = realSetInterval;
});
