/**
 * Additional branch coverage tests for ripple.js, api.js, and offline-sync.js (G-COV-3).
 * Uses direct ES imports without ?t= cache busting to keep V8 coverage stable.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const origWindow = globalThis.window;
const origDocument = globalThis.document;
const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
const origFetch = globalThis.fetch;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;
const origCustomEvent = globalThis.CustomEvent;

const docListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();

function makeEvent(type, extra = {}) {
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    clientX: extra.clientX,
    clientY: extra.clientY,
    touches: extra.touches,
    preventDefault() {},
    stopPropagation() {},
  };
}

function makeEl(tag = 'div', opts = {}) {
  const classes = new Set(opts.classes || []);
  const attrs = new Map(Object.entries(opts.attrs || {}));
  const listeners = new Map();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    className: [...classes].join(' '),
    dataset: { ...(opts.dataset || {}) },
    hidden: false,
    content: opts.content || '',
    textContent: opts.textContent || '',
    innerHTML: '',
    isConnected: true,
    parentNode: null,
    style: {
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
      transition: '',
      opacity: '',
      transform: '',
    },
    classList: {
      add: (...ns) => { ns.forEach(n => classes.add(n)); el.className = [...classes].join(' '); },
      remove: (...ns) => { ns.forEach(n => classes.delete(n)); el.className = [...classes].join(' '); },
      contains: n => classes.has(n),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    removeAttribute: k => attrs.delete(k),
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 100, height: 40 }),
    appendChild(child) {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = children.indexOf(child);
      if (idx >= 0) children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    remove() {
      el.isConnected = false;
      if (el.parentNode && el.parentNode.removeChild) el.parentNode.removeChild(el);
    },
    closest: opts.closest || (() => null),
    querySelector: sel => {
      if (sel.includes('flash-toast-close')) return el._closeBtn || null;
      if (sel.includes('.js-toast-msg')) return el._msgEl || null;
      return null;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of [...(listeners.get(evt.type) || [])]) fn(evt);
    },
  };
  if (tag.toLowerCase() === 'div' && opts.isToast) {
    el._msgEl = makeEl('div');
    el._closeBtn = makeEl('button');
  }
  return el;
}

const body = makeEl('body');
const docEl = makeEl('html', { attrs: { 'data-theme': 'dark' } });
const fakeDoc = {
  body,
  documentElement: docEl,
  getElementById: id => elementsById.get(id) || null,
  querySelector: sel => queryMap.get(sel) || null,
  querySelectorAll: sel => (queryMap.has(sel) ? queryMap.get(sel) : []),
  createElement: tag => makeEl(tag, { isToast: tag === 'div' }),
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(docListeners.get(evt.type) || [])]) fn(evt);
  },
};

globalThis.document = fakeDoc;
globalThis.window = {
  location: { origin: 'http://127.0.0.1:8000', host: '127.0.0.1:8000', hostname: '127.0.0.1', port: '8000', protocol: 'http:' },
  document: fakeDoc,
  addEventListener() {},
  playSuccessSound() {},
  playErrorSound() {},
  playClickSound() {},
};
Object.defineProperty(globalThis, 'navigator', {
  value: {
    onLine: true,
    vibrate() { throw new Error('blocked'); },
  },
  configurable: true,
  writable: true,
});
globalThis.CustomEvent = class CustomEvent {
  constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
};
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.clearTimeout = () => {};

test('ripple.js covers touch coordinates, vibrate failure, center fallback, and synthetic mousedown ignore', async () => {
  const { initRippleModule } = await import('../static/js/modules/ripple.js');
  initRippleModule();
  initRippleModule(); // idempotent guard

  const btn = makeEl('button', { classes: ['btn'] });
  btn.closest = () => btn;

  // Non-button ignored
  fakeDoc.dispatchEvent(makeEvent('touchstart', { target: {} }));

  // touchstart with touches[0] and throwing navigator.vibrate
  fakeDoc.dispatchEvent(makeEvent('touchstart', { target: btn, touches: [{ clientX: 25, clientY: 30 }] }));

  // Synthetic mousedown immediately after touchstart is ignored
  fakeDoc.dispatchEvent(makeEvent('mousedown', { target: btn, clientX: 25, clientY: 30 }));

  // touchstart without clientX/touches uses rect center fallback
  fakeDoc.dispatchEvent(makeEvent('touchstart', { target: btn }));
  assert.equal(btn.tagName, 'BUTTON');

  // Remove vibrate branch
  delete globalThis.navigator.vibrate;
  fakeDoc.dispatchEvent(makeEvent('touchstart', { target: btn, touches: [] }));
});

test('api.js covers dark theme toasts, sound hooks, error alias, no-bootstrap dismiss, and cross-host URL rewrite', async () => {
  const api = await import('../static/js/modules/api.js');

  assert.equal(api.absoluteUrl(''), '');
  assert.equal(api.absoluteUrl('http://127.0.0.1:8000/test'), 'http://127.0.0.1:8000/test');
  assert.equal(api.absoluteUrl('https://other.host:9999/api/x'), 'http://127.0.0.1:8000/api/x');
  assert.equal(api.absoluteUrl('http://[::invalid'), 'http://[::invalid');

  // Toast variants (dark theme, no bootstrap)
  delete globalThis.window.bootstrap;
  api.showToast('ok', 'success', { duration: 100 });
  api.showToast('boom', 'error', { autoHide: false });
  api.showToast('careful', 'warning', { duration: 'bad' });
  api.showToast(null, 'unknown-type');

  const container = makeEl('div', { id: 'toastContainer' });
  elementsById.set('toastContainer', container);
  docEl.setAttribute('data-theme', 'light');
  globalThis.window.bootstrap = {
    Toast: class {
      constructor(el) { this.el = el; }
      show() {}
      hide() { throw new Error('hide fail'); }
    },
  };
  api.showToast('bs toast', 'info', { duration: 50 });

  // scheduleToastDismiss edge cases
  api.scheduleToastDismiss(null, null, 100);
  const el = makeEl('div', { isToast: true });
  api.scheduleToastDismiss(el, null, 0);
  el._closeBtn.dispatchEvent(makeEvent('click'));
  assert.equal(el.isConnected, false);

  const el2 = makeEl('div', { isToast: true });
  api.scheduleToastDismiss(el2, { hide() {} }, 0);
  el2._closeBtn.dispatchEvent(makeEvent('click'));
  assert.equal(el2.isConnected, false);

  // headers without extra
  const hdrs = api.headers();
  assert.equal(hdrs['Content-Type'], 'application/json');
  delete globalThis.window.bootstrap;
  elementsById.clear();
});

test('offline-sync.js covers pill states and offline bulk/single early returns', async () => {
  const { updateNetworkPillUI, syncPendingOperations, syncOperationsBulk } = await import('../static/js/offline-sync.js');

  const pill = makeEl('div', { id: 'navNetworkStatus' });
  const dot = makeEl('span', { id: 'networkPillDot' });
  const icon = makeEl('i', { id: 'networkPillIcon' });
  const label = makeEl('span', { id: 'networkPillLabel' });
  elementsById.set('navNetworkStatus', pill);
  elementsById.set('networkPillDot', dot);
  elementsById.set('networkPillIcon', icon);
  elementsById.set('networkPillLabel', label);

  // Offline pill
  globalThis.navigator.onLine = false;
  await updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-offline'), true);
  assert.equal(label.textContent, 'Hors-ligne');

  // Offline guards
  assert.deepEqual(await syncPendingOperations(), { synced: 0, failed: 0, conflicts: 0 });
  assert.deepEqual(await syncOperationsBulk([{ id: 1 }]), { results: [] });

  // Active syncing skips overwrite
  pill.classList.add('is-syncing');
  await updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-syncing'), true);
  pill.classList.remove('is-syncing');

  // Online empty state
  globalThis.navigator.onLine = true;
  await updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-online'), true);
  assert.equal(label.textContent, 'En ligne');

  // Empty bulk sync
  assert.deepEqual(await syncOperationsBulk([]), { results: [] });
  elementsById.clear();
});

test.after(() => {
  globalThis.window = origWindow;
  globalThis.document = origDocument;
  if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
  else delete globalThis.navigator;
  globalThis.fetch = origFetch;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
  globalThis.CustomEvent = origCustomEvent;
});
