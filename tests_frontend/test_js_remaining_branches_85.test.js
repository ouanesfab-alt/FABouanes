/**
 * Targeted branch coverage tests for audio.js, contextMenu.js, instantNav.js,
 * and dashboard-fonts.js (G-COV-3, direct ES imports without ?t=).
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const origWindow = globalThis.window;
const origDocument = globalThis.document;
const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
const origLocalStorage = globalThis.localStorage;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;
const origSetInterval = globalThis.setInterval;
const origFetch = globalThis.fetch;
const origConfirm = globalThis.confirm;
const origCustomEvent = globalThis.CustomEvent;
const origRAF = globalThis.requestAnimationFrame;
const origDateNow = Date.now;

const docListeners = new Map();
const winListeners = new Map();
const elementsById = new Map();
const queryAllMap = new Map();
const headChildren = [];

function makeEvent(type, extra = {}) {
  let prevented = false;
  let stopped = false;
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    clientX: extra.clientX || 0,
    clientY: extra.clientY || 0,
    touches: extra.touches || null,
    preventDefault() { prevented = true; },
    stopPropagation() { stopped = true; },
    stopImmediatePropagation() { stopped = true; },
    get defaultPrevented() { return prevented; },
    get stopped() { return stopped; },
  };
}

function makeEl(tag = 'div', opts = {}) {
  const classes = new Set(opts.classes || []);
  const attrs = new Map(Object.entries(opts.attrs || {}));
  const listeners = new Map();
  const children = [];
  const styleProps = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    type: opts.type || '',
    href: opts.href || '',
    rel: '',
    as: '',
    title: '',
    action: '',
    target: '',
    textContent: opts.textContent || '',
    dataset: { ...(opts.dataset || {}) },
    offsetWidth: 200,
    offsetHeight: 150,
    parentNode: null,
    style: {
      display: '',
      left: '',
      top: '',
      opacity: '',
      transition: '',
      cursor: '',
      pointerEvents: '',
      setProperty: (k, v) => styleProps.set(k, String(v)),
      getPropertyValue: k => styleProps.get(k) || '',
    },
    classList: {
      add: (...ns) => ns.forEach(n => classes.add(n)),
      remove: (...ns) => ns.forEach(n => classes.delete(n)),
      contains: n => classes.has(n),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    hasAttribute: k => attrs.has(k),
    removeAttribute: k => attrs.delete(k),
    appendChild(c) { c.parentNode = el; children.push(c); return c; },
    removeChild(c) { const i = children.indexOf(c); if (i >= 0) children.splice(i, 1); c.parentNode = null; return c; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(evt) {
      for (const fn of [...(listeners.get(evt.type) || [])]) fn(evt);
    },
    closest: opts.closest || (() => null),
    querySelector: opts.querySelector || (() => null),
    querySelectorAll: opts.querySelectorAll || (() => []),
  };
  return el;
}

const head = makeEl('head');
head.appendChild = (c) => { c.parentNode = head; headChildren.push(c); return c; };
const fakeDoc = {
  readyState: 'complete',
  head,
  body: makeEl('body'),
  getElementById: id => elementsById.get(id) || null,
  querySelector: () => null,
  querySelectorAll: sel => queryAllMap.get(sel) || [],
  createElement: tag => makeEl(tag),
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  removeEventListener(type, fn) {
    const list = docListeners.get(type);
    if (!list) return;
    const idx = list.indexOf(fn);
    if (idx >= 0) list.splice(idx, 1);
  },
  dispatchEvent(evt) {
    for (const fn of [...(docListeners.get(evt.type) || [])]) fn(evt);
  },
};

globalThis.document = fakeDoc;
globalThis.window = {
  document: fakeDoc,
  innerWidth: 1280,
  innerHeight: 800,
  location: { origin: 'http://127.0.0.1:8000', host: '127.0.0.1:8000', hostname: '127.0.0.1', port: '8000', protocol: 'http:', href: 'http://127.0.0.1:8000/' },
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(winListeners.get(evt.type) || [])]) fn(evt);
  },
};
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  writable: true,
  value: { userAgent: 'Mozilla/5.0 (Windows NT 10.0)' },
});
globalThis.localStorage = {
  getItem() { throw new Error('storage blocked'); },
  setItem() { throw new Error('storage blocked'); },
};
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.clearTimeout = () => {};
globalThis.setInterval = () => 1;
globalThis.confirm = () => false;
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.requestAnimationFrame = fn => fn();

test('audio.js covers blocked localStorage, muted toggles, missing AudioContext, and suspended resume', async () => {
  const { initAudioModule } = await import('../static/js/modules/audio.js');
  const icon = makeEl('i', { id: 'audioToggleIcon' });
  const btn = makeEl('button', { id: 'audioToggleBtnNavbar' });
  elementsById.set('audioToggleIcon', icon);
  elementsById.set('audioToggleBtnNavbar', btn);

  // Blocked storage falls back to enabled=true, no AudioContext returns safely
  initAudioModule();
  globalThis.window.playSuccessSound();
  globalThis.window.playErrorSound();
  globalThis.window.playClickSound('crisp');
  globalThis.window.playClickSound('warning');
  globalThis.window.playClickSound('soft');

  // Toggle off -> muted icon, sounds no-op
  btn.dispatchEvent(makeEvent('click', { target: btn }));
  assert.equal(icon.className, 'bi bi-volume-mute-fill');
  globalThis.window.playSuccessSound();
  globalThis.window.playErrorSound();
  globalThis.window.playClickSound();

  // Provide throwing AudioContext then working suspended AudioContext (with readable 'false' preference so toggle() enables)
  globalThis.localStorage = { getItem: () => 'false', setItem() {} };
  globalThis.window.AudioContext = class ThrowCtx { constructor() { throw new Error('blocked'); } };
  btn.dispatchEvent(makeEvent('click', { target: btn }));
  assert.equal(icon.className, 'bi bi-volume-up-fill');

  globalThis.localStorage = { getItem: () => 'true', setItem() {} };
  globalThis.window.AudioContext = class FakeCtx {
    constructor() { this.state = 'suspended'; this.currentTime = 0; this.destination = {}; }
    resume() { return Promise.reject(new Error('no gesture')); }
    createOscillator() { return { connect() {}, type: '', frequency: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, start() {}, stop() {} }; }
    createGain() { return { connect() {}, gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} } }; }
    createBiquadFilter() { return { connect() {}, type: '', frequency: { setValueAtTime() {}, exponentialRampToValueAtTime() {} } }; }
  };
  btn.dispatchEvent(makeEvent('click', { target: btn })); // disables
  globalThis.localStorage = { getItem: () => 'false', setItem() {} };
  btn.dispatchEvent(makeEvent('click', { target: btn })); // enables with FakeCtx
  globalThis.window.playClickSound('crisp');
  globalThis.window.playClickSound('warning');
  globalThis.window.playClickSound('soft');
  globalThis.window.playSuccessSound();
  globalThis.window.playErrorSound();

  // Delegated click styles on crisp, warning, and soft targets
  for (const cls of ['btn-primary', 'btn-danger', 'btn-secondary']) {
    const target = makeEl('button', { classes: [cls] });
    target.closest = () => target;
    fakeDoc.dispatchEvent(makeEvent('click', { target }));
  }

  delete globalThis.window.AudioContext;
  elementsById.clear();
});

test('contextMenu.js covers edit-link fallback, non-target hide, and touch long-press click suppression', async () => {
  const { initContextMenuModule } = await import('../static/js/modules/contextMenu.js');
  const menu = makeEl('div', { id: 'contextMenu' });
  const titleEl = makeEl('div', { id: 'contextTitle' });
  const editLink = makeEl('a', { id: 'contextEdit' });
  const printLink = makeEl('a', { id: 'contextPrint' });
  const deleteForm = makeEl('form', { id: 'contextDeleteForm' });
  const deleteBtn = makeEl('button', { id: 'contextDelete' });
  Object.entries({
    contextMenu: menu,
    contextTitle: titleEl,
    contextEdit: editLink,
    contextPrint: printLink,
    contextDeleteForm: deleteForm,
    contextDelete: deleteBtn,
  }).forEach(([k, v]) => elementsById.set(k, v));

  initContextMenuModule();

  // Non-target right-click hides menu
  menu.style.display = 'block';
  const outside = makeEl('div');
  fakeDoc.dispatchEvent(makeEvent('contextmenu', { target: outside }));
  assert.equal(menu.style.display, 'none');

  // Target with edit anchor fallback and very long label (>26 chars)
  const editAnchor = makeEl('a', { href: 'http://127.0.0.1:8000/items/1/edit' });
  const row = makeEl('tr', {
    classes: ['context-target'],
    dataset: { printUrl: '/print/sale/1', deleteUrl: '/delete/1', label: 'A'.repeat(40) },
    querySelector: sel => (sel.includes('edit') ? editAnchor : null),
  });
  row.closest = sel => (sel.includes('context-target') ? row : null);
  fakeDoc.dispatchEvent(makeEvent('contextmenu', { target: row, clientX: 50, clientY: 50 }));
  assert.equal(menu.style.display, 'block');
  assert.equal(editLink.href, 'http://127.0.0.1:8000/items/1/edit');
  assert.ok(titleEl.textContent.endsWith('…'));

  // Delete button click with confirm() === false prevents default
  const delEvt = makeEvent('click', { target: deleteBtn });
  deleteBtn.onclick(delEvt);
  assert.equal(delEvt.defaultPrevented, true);

  // Touch long-press opens menu, then immediate click outside is suppressed
  let fakeNow = 10000;
  Date.now = () => fakeNow;
  fakeDoc.dispatchEvent(makeEvent('touchstart', { target: row, touches: [{ clientX: 30, clientY: 40 }] }));
  fakeNow += 100;
  const suppressedClick = makeEvent('click', { target: outside });
  fakeDoc.dispatchEvent(suppressedClick);
  assert.equal(suppressedClick.defaultPrevented, true);

  Date.now = origDateNow;
  elementsById.clear();
});

test('instantNav.js covers navigateTo(replace), prefetch link append, and full destroy cleanup', async () => {
  const instantNav = await import('../static/js/modules/instantNav.js');
  let replacedUrl = '';
  globalThis.window.location.replace = (u) => { replacedUrl = u; };

  instantNav.initInstantNavModule();
  instantNav.prefetchPrimaryRoutes();

  // Hover same-origin link appends <link rel="prefetch">
  const link = makeEl('a', { href: 'http://127.0.0.1:8000/contacts' });
  link.closest = sel => (sel === 'a' ? link : null);
  fakeDoc.dispatchEvent(makeEvent('mouseover', { target: link }));
  fakeDoc.dispatchEvent(makeEvent('mouseout', { target: link }));
  assert.ok(headChildren.some(c => c.rel === 'prefetch' && c.href.includes('/contacts')));

  // destroyDashboardCharts error path inside destroyAllCharts
  globalThis.window.destroyDashboardCharts = () => { throw new Error('boom'); };
  globalThis.window.kpiChartInstance = { destroy() { throw new Error('boom'); } };
  globalThis.window.reportChartInstances = { a: { destroy() { throw new Error('boom'); } } };
  globalThis.window.Chart = { instances: { b: { destroy() { throw new Error('boom'); } } } };

  await instantNav.navigateTo('http://127.0.0.1:8000/catalog', false);
  assert.equal(replacedUrl, 'http://127.0.0.1:8000/catalog');

  const rainbowStyle = makeEl('style', { id: 'rainbow-nav-style' });
  head.appendChild(rainbowStyle);
  elementsById.set('rainbow-nav-style', rainbowStyle);
  instantNav.destroyInstantNavModule();
  assert.equal(rainbowStyle.parentNode, null);

  delete globalThis.window.destroyDashboardCharts;
  delete globalThis.window.kpiChartInstance;
  delete globalThis.window.reportChartInstances;
  delete globalThis.window.Chart;
  elementsById.clear();
});

test('dashboard-fonts.js covers applyCurrent on fab:page-loaded when palette fetch fails', async () => {
  const brand = makeEl('span', { classes: ['nav-brand-title'] });
  brand.closest = sel => (sel.includes('nav-brand-title') ? brand : null);
  queryAllMap.set('.nav-brand-title, .nav-brand-text, .fab-logo-text-main', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title, .page-title-main', [brand]);
  globalThis.fetch = async () => { throw new Error('offline'); };

  await import('../static/js/modules/dashboard-fonts.js');
  await new Promise(r => origSetTimeout(r, 15));
  // Click rotates both (sets currentFontIdx and currentColorIdx while dataLoaded === false)
  fakeDoc.dispatchEvent(makeEvent('click', { target: brand }));
  // fab:page-loaded now enters applyCurrent() with both indices >= 0
  fakeDoc.dispatchEvent(new CustomEvent('fab:page-loaded'));
  assert.ok(brand.style.getPropertyValue('font-family'));
  assert.ok(brand.style.getPropertyValue('color'));
  queryAllMap.clear();
});

test.after(() => {
  Date.now = origDateNow;
  globalThis.window = origWindow;
  globalThis.document = origDocument;
  if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
  else delete globalThis.navigator;
  globalThis.localStorage = origLocalStorage;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
  globalThis.setInterval = origSetInterval;
  globalThis.fetch = origFetch;
  globalThis.confirm = origConfirm;
  globalThis.CustomEvent = origCustomEvent;
  globalThis.requestAnimationFrame = origRAF;
});
