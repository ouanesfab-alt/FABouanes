/**
 * Targeted branch coverage tests for layout.js and dashboard-fonts.js (G-COV-3).
 * Uses direct ES imports without ?t= cache busting to keep V8 reports stable.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const origWindow = globalThis.window;
const origDocument = globalThis.document;
const origFetch = globalThis.fetch;
const origLocalStorage = globalThis.localStorage;
const origSessionStorage = globalThis.sessionStorage;
const origSetTimeout = globalThis.setTimeout;
const origSetInterval = globalThis.setInterval;
const origRAF = globalThis.requestAnimationFrame;
const origCustomEvent = globalThis.CustomEvent;
const origEvent = globalThis.Event;

const docListeners = new Map();
const winListeners = new Map();
const vpListeners = new Map();
const elementsById = new Map();
const queryAllMap = new Map();
const localMap = new Map();
const sessionMap = new Map();

function makeEvent(type, extra = {}) {
  let prevented = false;
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    currentTarget: extra.currentTarget || null,
    key: extra.key || '',
    preventDefault() { prevented = true; },
    stopPropagation() {},
    stopImmediatePropagation() {},
    get defaultPrevented() { return prevented; },
  };
}

function makeEl(tag = 'div', opts = {}) {
  const classes = new Set(opts.classes || []);
  const attrs = new Map(Object.entries(opts.attrs || {}));
  const listeners = new Map();
  const styleProps = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    name: opts.name || '',
    type: opts.type || '',
    value: opts.value ?? '',
    href: opts.href || '',
    action: opts.action || '',
    checked: Boolean(opts.checked),
    hidden: Boolean(opts.hidden),
    elements: opts.elements || [],
    dataset: { ...(opts.dataset || {}) },
    style: {
      overflow: '',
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
      toggle: (n, f) => {
        const next = f === undefined ? !classes.has(n) : Boolean(f);
        if (next) classes.add(n); else classes.delete(n);
        return next;
      },
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    removeAttribute: k => attrs.delete(k),
    scrollIntoView() { el.scrolled = true; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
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

const fakeDoc = {
  readyState: 'complete',
  body: makeEl('body'),
  activeElement: null,
  getElementById: id => elementsById.get(id) || null,
  querySelector: () => null,
  querySelectorAll: sel => queryAllMap.get(sel) || [],
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(docListeners.get(evt.type) || [])]) fn(evt);
  },
};

const fakeVP = {
  height: 800,
  addEventListener(type, fn) {
    if (!vpListeners.has(type)) vpListeners.set(type, []);
    vpListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(vpListeners.get(evt.type) || [])]) fn(evt);
  },
};

globalThis.document = fakeDoc;
globalThis.window = {
  document: fakeDoc,
  innerWidth: 360,
  innerHeight: 800,
  visualViewport: fakeVP,
  location: { protocol: 'http:', host: '127.0.0.1:8000', href: 'http://127.0.0.1:8000/', pathname: '/x' },
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(winListeners.get(evt.type) || [])]) fn(evt);
  },
};
globalThis.localStorage = {
  getItem: k => (localMap.has(k) ? localMap.get(k) : null),
  setItem: (k, v) => localMap.set(k, String(v)),
  removeItem: k => localMap.delete(k),
};
globalThis.sessionStorage = {
  getItem: k => (sessionMap.has(k) ? sessionMap.get(k) : null),
  setItem: (k, v) => sessionMap.set(k, String(v)),
  removeItem: k => sessionMap.delete(k),
};
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.setInterval = () => 1;
globalThis.requestAnimationFrame = fn => fn();
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.Event = class Event { constructor(type) { this.type = type; } };

test('layout.js covers openInvoice, switch restore/toggle, drawer, mobile keyboard, and auto-draft', async () => {
  const { openInvoice, initLayoutModule } = await import('../static/js/modules/layout.js');

  // openInvoice variants
  openInvoice(makeEvent('click'), '#');
  openInvoice(makeEvent('click'), 'javascript:void(0)');
  openInvoice(makeEvent('click'), '/print/sale/1');
  assert.equal(globalThis.window.location.href, 'http://127.0.0.1:8000/print/sale/1');
  openInvoice(null, '');

  // Switch root with saved target restored + clicking active button clears storage
  const placeholder = makeEl('div', { id: 'swPlaceholder' });
  const panelA = makeEl('div', { id: 'panelA', hidden: true });
  const btnA = makeEl('button', { attrs: { 'data-fab-switch-target': 'panelA' } });
  const btnMissing = makeEl('button', { attrs: { 'data-fab-switch-target': 'panelMissing' } });
  const swRoot = makeEl('div', {
    id: 'dashboardSwitchButtons',
    attrs: { 'data-fab-switch-placeholder': 'swPlaceholder' },
    querySelectorAll: () => [btnA, btnMissing],
  });
  elementsById.set('swPlaceholder', placeholder);
  elementsById.set('panelA', panelA);
  localMap.set('fab_dash_tab', 'panelA');

  // Drawer + accordion
  const drawerBtn = makeEl('button', { id: 'drawerBtn' });
  const drawerClose = makeEl('button', { id: 'drawerClose' });
  const navOverlay = makeEl('div', { id: 'navOverlay' });
  const drawerLink = makeEl('a');
  const navDrawer = makeEl('div', { id: 'navDrawer', querySelectorAll: () => [drawerLink] });
  elementsById.set('drawerBtn', drawerBtn);
  elementsById.set('drawerClose', drawerClose);
  elementsById.set('navOverlay', navOverlay);
  elementsById.set('navDrawer', navDrawer);

  // Auto-draft form (checkbox group, single checkbox, radio, text)
  const cb1 = makeEl('input', { name: 'tags', type: 'checkbox', value: 'a' });
  const cb2 = makeEl('input', { name: 'tags', type: 'checkbox', value: 'b' });
  const cbSingle = makeEl('input', { name: 'flag', type: 'checkbox', value: '1' });
  const r1 = makeEl('input', { name: 'mode', type: 'radio', value: 'cash' });
  const txt = makeEl('input', { name: 'note', type: 'text', value: '' });
  const draftForm = makeEl('form', {
    id: 'myDraftForm',
    elements: [cb1, cb2, cbSingle, r1, txt],
    querySelectorAll: sel => {
      if (sel.includes('tags')) return [cb1, cb2];
      if (sel.includes('flag')) return [cbSingle];
      if (sel.includes('mode')) return [r1];
      if (sel.includes('note')) return [txt];
      return [];
    },
  });
  sessionMap.set('fab_draft_myDraftForm', JSON.stringify({
    tags: ['b'],
    flag: true,
    mode: 'cash',
    note: 'saved note',
  }));

  queryAllMap.set('[data-fab-switch-root]', [swRoot]);
  queryAllMap.set('form[data-auto-save-draft]', [draftForm]);

  initLayoutModule();
  assert.equal(panelA.hidden, false);
  assert.equal(cb2.checked, true);
  assert.equal(cbSingle.checked, true);
  assert.equal(r1.checked, true);
  assert.equal(txt.value, 'saved note');

  // Toggle active switch off + click missing target
  btnA.dispatchEvent(makeEvent('click'));
  assert.equal(panelA.hidden, true);
  assert.equal(localMap.has('fab_dash_tab'), false);
  btnMissing.dispatchEvent(makeEvent('click'));
  btnA.dispatchEvent(makeEvent('click'));
  assert.equal(panelA.hidden, false);

  // Trigger draft save
  cb1.checked = true;
  draftForm.dispatchEvent(makeEvent('input'));
  draftForm.dispatchEvent(makeEvent('change'));
  assert.ok(sessionMap.get('fab_draft_myDraftForm').includes('saved note'));
  draftForm.dispatchEvent(makeEvent('submit'));

  // Drawer open -> Escape -> open -> link click -> close
  drawerBtn.dispatchEvent(makeEvent('click'));
  assert.equal(navDrawer.classList.contains('open'), true);
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
  assert.equal(navDrawer.classList.contains('open'), false);
  drawerBtn.dispatchEvent(makeEvent('click'));
  drawerLink.dispatchEvent(makeEvent('click'));
  assert.equal(navDrawer.classList.contains('open'), false);

  // Accordion toggle
  const grp = makeEl('div', { classes: ['drawer-group'] });
  const accBtn = makeEl('button', { closest: sel => (sel === '[data-drawer-toggle]' ? accBtn : sel === '.drawer-group' ? grp : null) });
  fakeDoc.dispatchEvent(makeEvent('click', { target: accBtn }));
  assert.equal(grp.classList.contains('open'), true);
  fakeDoc.dispatchEvent(makeEvent('click', { target: accBtn }));
  assert.equal(grp.classList.contains('open'), false);

  // Mobile virtual keyboard guard (open -> scroll, desktop -> remove)
  fakeDoc.activeElement = txt;
  fakeVP.height = 400;
  fakeVP.dispatchEvent(makeEvent('resize'));
  assert.equal(fakeDoc.body.classList.contains('keyboard-visible'), true);
  assert.equal(txt.scrolled, true);
  fakeDoc.dispatchEvent(makeEvent('focusin', { target: txt }));
  fakeDoc.activeElement = makeEl('div');
  fakeDoc.dispatchEvent(makeEvent('focusout'));
  assert.equal(fakeDoc.body.classList.contains('keyboard-visible'), false);
  globalThis.window.innerWidth = 1280;
  fakeVP.dispatchEvent(makeEvent('resize'));

  elementsById.clear();
  queryAllMap.clear();
});

test('dashboard-fonts.js covers full palette fetch, click rotation, and fab:page-loaded after load', async () => {
  const brand = makeEl('span', { classes: ['nav-brand-title'] });
  brand.closest = sel => (sel.includes('nav-brand-title') ? brand : null);
  queryAllMap.set('.nav-brand-title, .nav-brand-text, .fab-logo-text-main', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title', [brand]);
  queryAllMap.set('.fab-logo-text-main, .nav-brand-title, .page-title-main', [brand]);

  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      fonts: [{ name: 'F1', stack: 'Arial' }, { name: 'F2', stack: 'Georgia' }],
      colors: ['#111111', '#222222'],
    }),
  });
  globalThis.document.readyState = 'complete';
  await import('../static/js/modules/dashboard-fonts.js');
  await new Promise(r => origSetTimeout(r, 20));

  fakeDoc.dispatchEvent(makeEvent('click', { target: brand }));
  fakeDoc.dispatchEvent(new CustomEvent('fab:page-loaded'));
  assert.equal(brand.style.cursor, 'pointer');
  queryAllMap.clear();
});

test.after(() => {
  globalThis.window = origWindow;
  globalThis.document = origDocument;
  globalThis.fetch = origFetch;
  globalThis.localStorage = origLocalStorage;
  globalThis.sessionStorage = origSessionStorage;
  globalThis.setTimeout = origSetTimeout;
  globalThis.setInterval = origSetInterval;
  globalThis.requestAnimationFrame = origRAF;
  globalThis.CustomEvent = origCustomEvent;
  globalThis.Event = origEvent;
});
