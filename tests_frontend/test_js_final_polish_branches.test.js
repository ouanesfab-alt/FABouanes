import assert from 'node:assert/strict';
import test from 'node:test';

import { initLayoutModule } from '../static/js/modules/layout.js';

test('instantNav.js navigateTo(url, true) assigns window.location.href', async () => {
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  const prevRAF = globalThis.requestAnimationFrame;
  const location = { href: '', replace() {} };
  globalThis.requestAnimationFrame = () => 0;
  globalThis.window = { location, dispatchEvent() {} };
  globalThis.document = {
    body: { appendChild() {}, querySelector() { return null; } },
    createElement: () => ({ id: '', className: '', style: {}, remove() {} }),
    getElementById: () => null,
    dispatchEvent() {},
  };
  try {
    const { navigateTo } = await import('../static/js/modules/instantNav.js');
    await navigateTo('/clients', true);
    assert.equal(location.href, '/clients');
  } finally {
    globalThis.window = prevWin;
    globalThis.document = prevDoc;
    globalThis.requestAnimationFrame = prevRAF;
  }
});

test('layout.js fallback dropdown closes when toggled off', () => {
  const listeners = new Map();
  const makeClassList = (initial = []) => {
    const set = new Set(initial);
    return {
      contains: (c) => set.has(c),
      add: (c) => set.add(c),
      remove: (c) => set.delete(c),
      toggle: (c, f) => (f === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : (f ? set.add(c) : set.delete(c))),
    };
  };
  const menu = { classList: makeClassList(['show']), dataset: { fabFallback: '1' } };
  const parent = { classList: makeClassList(['dropdown', 'show']), querySelector: () => menu };
  const trigger = {
    closest: (s) => (s === '.dropdown' ? parent : null),
    setAttribute(k, v) { this[k] = v; },
    dataset: {},
  };
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  globalThis.window = { innerWidth: 1280, location: { pathname: '/' }, bootstrap: null };
  globalThis.document = {
    body: { classList: makeClassList([]) },
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener: (t, fn) => {
      if (!listeners.has(t)) listeners.set(t, []);
      listeners.get(t).push(fn);
    },
  };
  try {
    initLayoutModule();
    (listeners.get('click') || []).forEach((fn) =>
      fn({
        preventDefault() {},
        stopPropagation() {},
        target: { closest: (s) => (s === '[data-bs-toggle="dropdown"], .nav-link-menu' ? trigger : null) },
      })
    );
    assert.equal(menu.classList.contains('show'), false);
    assert.equal(menu.dataset.fabFallback, undefined);
    assert.equal(trigger['aria-expanded'], 'false');
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
  }
});

test('tables.js covers European decimal parsing, URL ?q= hydration and replaceState filter sync', async () => {
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevGetComputedStyle = globalThis.getComputedStyle;
  const replaced = [];

  const makeClassList = (initial = []) => {
    const set = new Set(initial);
    return {
      contains: (c) => set.has(c),
      add: (...cs) => cs.forEach((c) => set.add(c)),
      remove: (...cs) => cs.forEach((c) => set.delete(c)),
    };
  };
  const makeEl = (tag, text = '') => {
    const listeners = new Map();
    const attrs = new Map();
    return {
      tagName: tag,
      textContent: text,
      innerHTML: '',
      value: '',
      title: '',
      className: '',
      dataset: {},
      style: {},
      colSpan: 1,
      children: [],
      parentNode: null,
      parentElement: null,
      classList: makeClassList(),
      appendChild(child) {
        child.parentNode = this;
        child.parentElement = this;
        this.children.push(child);
        return child;
      },
      insertBefore(node) {
        node.parentNode = this;
        this.children.unshift(node);
        return node;
      },
      setAttribute: (k, v) => attrs.set(k, v),
      getAttribute: (k) => attrs.get(k) ?? null,
      querySelector(sel) {
        if (sel === 'input' && this.className === 'table-search') return inputEl;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === 'tr') return rows;
        if (sel === 'thead th') return headers;
        if (sel === 'table') return [table];
        return [];
      },
      closest: (s) => (s === '.table-shell' || s === '.table-responsive' ? table : null),
      getBoundingClientRect: () => ({ top: 0 }),
      addEventListener(t, fn) {
        if (!listeners.has(t)) listeners.set(t, []);
        listeners.get(t).push(fn);
      },
      dispatch(t) {
        (listeners.get(t) || []).forEach((fn) => fn({ key: 'Enter', preventDefault() {} }));
      },
      click() { this.dispatch('click'); },
    };
  };

  const inputEl = makeEl('INPUT');
  const thAmount = makeEl('TH', 'Montant');
  const headers = [thAmount];
  const r1 = makeEl('TR', '1.234,56');
  const r2 = makeEl('TR', '2.500,00');
  r1.cells = [makeEl('TD', '1.234,56')];
  r2.cells = [makeEl('TD', '2.500,00')];
  const rows = [r1, r2];
  const tbody = makeEl('TBODY');
  tbody.querySelectorAll = (sel) => (sel === 'tr' ? rows : []);
  const table = makeEl('TABLE');
  table.tBodies = [tbody];
  const parent = makeEl('DIV');
  table.parentNode = parent;
  table.parentElement = parent;

  globalThis.getComputedStyle = () => ({ getPropertyValue: () => '70' });
  globalThis.window = {
    location: { search: '?q=1.234', href: 'http://localhost/sales?q=1.234', toString() { return this.href; } },
    history: { replaceState: (_s, _t, u) => replaced.push(String(u)) },
    addEventListener() {},
    setTimeout: (fn) => { fn(); return 0; },
    scrollY: 0,
    scrollTo() {},
  };
  globalThis.document = {
    documentElement: makeEl('HTML'),
    body: makeEl('BODY'),
    createElement: (t) => makeEl(t.toUpperCase()),
    querySelector: () => null,
    querySelectorAll: (sel) => (sel.includes('table') ? [table] : []),
    getElementById: () => null,
    addEventListener() {},
  };
  // Wrap URL safely with current window.location
  const OrigURL = globalThis.URL;
  globalThis.URL = class extends OrigURL {
    constructor(input, base) {
      super(input && typeof input === 'object' ? input.href : input, base);
    }
  };

  try {
    const { initTablesModule } = await import('../static/js/modules/tables.js');
    initTablesModule();
    assert.equal(inputEl.value, '1.234');
    // Sort column triggers parseNumber European branch (1.234,56 vs 2.500,00)
    thAmount.click();
    assert.equal(thAmount.getAttribute('aria-sort'), 'descending');
    // Filter set then clear hits both replaceState branches
    inputEl.value = '2.500';
    inputEl.dispatch('input');
    inputEl.value = '';
    inputEl.dispatch('input');
    assert.equal(replaced.length, 2);
    assert.ok(replaced[0].includes('q=2.500'));
    assert.ok(!replaced[1].includes('q='));
  } finally {
    globalThis.URL = OrigURL;
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.getComputedStyle = prevGetComputedStyle;
  }
});
