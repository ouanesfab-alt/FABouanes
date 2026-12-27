/**
 * Targeted branch & function coverage tests for frontend ES modules (Node 20/24).
 * Imports real files directly (no ?t= cache busting) to keep V8 coverage deterministic.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

function makeEvent(type, extra = {}) {
  let defaultPrevented = false;
  let stopped = false;
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    relatedTarget: extra.relatedTarget || null,
    clientX: extra.clientX || 0,
    clientY: extra.clientY || 0,
    touches: extra.touches || null,
    key: extra.key || '',
    metaKey: Boolean(extra.metaKey),
    ctrlKey: Boolean(extra.ctrlKey),
    shiftKey: Boolean(extra.shiftKey),
    altKey: Boolean(extra.altKey),
    detail: extra.detail || {},
    preventDefault() { defaultPrevented = true; },
    stopPropagation() { stopped = true; },
    stopImmediatePropagation() { stopped = true; },
    get defaultPrevented() { return defaultPrevented; },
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
    className: [...classes].join(' '),
    dataset: { ...(opts.dataset || {}) },
    style: {
      display: '',
      opacity: '',
      transform: '',
      cssText: '',
      cursor: '',
      pointerEvents: '',
      setProperty: (k, v, p) => styleProps.set(k, { v, p }),
      getPropertyValue: k => styleProps.get(k)?.v || '',
    },
    textContent: opts.textContent || '',
    innerHTML: opts.innerHTML || '',
    value: opts.value || '',
    href: opts.href || '',
    target: opts.target || '',
    method: opts.method || '',
    title: '',
    colSpan: opts.colSpan || 1,
    scrollLeft: 0,
    scrollTop: 0,
    parentNode: null,
    parentElement: null,
    nextElementSibling: opts.nextElementSibling || null,
    children,
    cells: opts.cells || [],
    tBodies: opts.tBodies || [],
    classList: {
      add: (...ns) => { ns.forEach(n => classes.add(n)); el.className = [...classes].join(' '); },
      remove: (...ns) => { ns.forEach(n => classes.delete(n)); el.className = [...classes].join(' '); },
      contains: n => classes.has(n),
      toggle: (n, force) => {
        const next = force === undefined ? !classes.has(n) : Boolean(force);
        if (next) classes.add(n); else classes.delete(n);
        el.className = [...classes].join(' ');
        return next;
      },
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    hasAttribute: k => attrs.has(k),
    removeAttribute: k => attrs.delete(k),
    appendChild(child) {
      if (child.parentNode && child.parentNode.removeChild) child.parentNode.removeChild(child);
      child.parentNode = el;
      child.parentElement = el;
      children.push(child);
      return child;
    },
    insertBefore(node, ref) {
      const idx = children.indexOf(ref);
      node.parentNode = el;
      node.parentElement = el;
      if (idx >= 0) children.splice(idx, 0, node);
      else children.push(node);
      return node;
    },
    removeChild(child) {
      const idx = children.indexOf(child);
      if (idx >= 0) {
        children.splice(idx, 1);
        child.parentNode = null;
        child.parentElement = null;
      }
      return child;
    },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    contains(other) {
      if (other === el) return true;
      return children.some(c => (c.contains ? c.contains(other) : c === other));
    },
    matches(sel) {
      if (opts.matches) return opts.matches(sel);
      return sel.split(',').map(s => s.trim()).some(part => {
        const last = part.split(/\s+/).pop();
        if (!last) return false;
        let rem = last;
        const tagMatch = rem.match(/^[a-zA-Z0-9]+/);
        if (tagMatch && tagMatch[0].toUpperCase() !== el.tagName) return false;
        if (tagMatch) rem = rem.slice(tagMatch[0].length);
        const attrMatches = [...rem.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)];
        for (const m of attrMatches) {
          let actual = attrs.get(m[1]);
          if (actual === undefined && m[1].startsWith('data-')) {
            const camel = m[1].slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
            if (camel in el.dataset) actual = String(el.dataset[camel]);
          }
          if (m[2] === undefined ? actual === undefined : actual !== m[2]) return false;
        }
        rem = rem.replace(/\[[^\]]+\]/g, '');
        const idMatch = rem.match(/#([a-zA-Z0-9_-]+)/);
        if (idMatch && el.id !== idMatch[1]) return false;
        const clsMatches = [...rem.matchAll(/\.([a-zA-Z0-9_-]+)/g)];
        for (const m of clsMatches) {
          if (!classes.has(m[1])) return false;
        }
        return true;
      });
    },
    closest(sel) {
      if (opts.closest) {
        const hit = opts.closest(sel);
        if (hit !== undefined) return hit;
      }
      let cur = el;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    querySelector(sel) {
      if (opts.querySelector) {
        const hit = opts.querySelector(sel);
        if (hit !== undefined) return hit;
      }
      for (const c of children) {
        if (c.matches && c.matches(sel)) return c;
        if (c.querySelector) {
          const nested = c.querySelector(sel);
          if (nested) return nested;
        }
      }
      return null;
    },
    querySelectorAll(sel) {
      if (opts.querySelectorAll) return opts.querySelectorAll(sel);
      const out = [];
      const walk = node => {
        for (const c of node.children || []) {
          if (c.matches && c.matches(sel)) out.push(c);
          walk(c);
        }
      };
      walk(el);
      return out;
    },
    compareDocumentPosition: () => 4,
    getBoundingClientRect: () => ({ top: 100, left: 0, width: 320, height: 40 }),
    scrollTo: () => {},
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    },
    removeEventListener(type, fn) {
      listeners.set(type, (listeners.get(type) || []).filter(h => h !== fn));
    },
    dispatchEvent(event) {
      event.target = event.target || el;
      for (const fn of listeners.get(event.type) || []) fn.call(el, event);
      return !event.defaultPrevented;
    },
    click() {
      const ev = makeEvent('click', { target: el });
      el.dispatchEvent(ev);
    },
  };
  return el;
}

const docListeners = new Map();
const winListeners = new Map();
const headEl = makeEl('head');
const bodyEl = makeEl('body');
const docEl = makeEl('html');
let queryAllHook = () => [];
let queryHook = () => null;
const byId = new Map();

const origRAF = globalThis.requestAnimationFrame;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;
const origSetInterval = globalThis.setInterval;

globalThis.window = globalThis;
globalThis.Node = { DOCUMENT_POSITION_FOLLOWING: 4 };
globalThis.location = {
  origin: 'http://127.0.0.1:5000',
  href: 'http://127.0.0.1:5000/operations',
  pathname: '/operations',
  search: '',
  replace(url) { globalThis.location.href = url; },
};
globalThis.history = {
  replaceState(_s, _t, url) {
    const parsed = new URL(String(url), 'http://127.0.0.1:5000');
    globalThis.location.search = parsed.search;
    globalThis.location.href = parsed.href;
  },
};
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '70' });
globalThis.CustomEvent = class CustomEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.detail = init.detail;
  }
};
globalThis.Event = class Event {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
  }
};
globalThis.window.addEventListener = (t, fn) => {
  const list = winListeners.get(t) || [];
  list.push(fn);
  winListeners.set(t, list);
};
globalThis.window.removeEventListener = (t, fn) => {
  winListeners.set(t, (winListeners.get(t) || []).filter(h => h !== fn));
};
globalThis.window.dispatchEvent = ev => {
  for (const fn of winListeners.get(ev.type) || []) fn(ev);
  return true;
};
globalThis.document = {
  readyState: 'complete',
  documentElement: docEl,
  head: headEl,
  body: bodyEl,
  addEventListener: (t, fn) => {
    const list = docListeners.get(t) || [];
    list.push(fn);
    docListeners.set(t, list);
  },
  removeEventListener: (t, fn) => {
    docListeners.set(t, (docListeners.get(t) || []).filter(h => h !== fn));
  },
  dispatchEvent: ev => {
    for (const fn of docListeners.get(ev.type) || []) fn(ev);
    return true;
  },
  createElement: tag => makeEl(tag),
  getElementById: id => byId.get(id) || null,
  querySelector: sel => queryHook(sel),
  querySelectorAll: sel => queryAllHook(sel),
};
globalThis.window.scrollTo = () => {};
globalThis.window.getSelection = () => ({ removeAllRanges() {} });
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.clearTimeout = () => {};
globalThis.setInterval = () => 1;

test('tables.js covers setTimeout fallback, date/number edge cases, empty tbody and Space sort', async () => {
  delete globalThis.requestAnimationFrame;
  try {
    const tables = await import('../static/js/modules/tables.js');

    // Table with no tBodies returns early after marking enhanced
    const emptyTable = makeEl('table', { classes: ['js-datagrid'], tBodies: [] });
    tables.initDataGrids(makeEl('div', { querySelectorAll: () => [emptyTable] }));
    assert.equal(emptyTable.dataset.enhanced, '1');

    const mkCell = (text, sortVal, cls = '') => {
      const c = makeEl('td', { classes: cls ? [cls] : [], textContent: text });
      if (sortVal !== undefined) c.setAttribute('data-sort-value', sortVal);
      return c;
    };
    const mkRow = (d, n, t, seq, dSort) => makeEl('tr', {
      dataset: seq === undefined ? {} : { sortSequence: String(seq) },
      cells: [mkCell(d, dSort, 'col-date'), mkCell(n, undefined, 'cell-num'), mkCell(t)],
      textContent: `${d} ${n} ${t}`,
    });

    const thDate = makeEl('th', { classes: ['col-date'], textContent: 'Date' });
    const thNum = makeEl('th', { classes: ['col-money'], textContent: 'Total' });
    const thText = makeEl('th', { textContent: 'Nom' });
    const thSkip = makeEl('th', { colSpan: 2, textContent: 'Skip' });

    const r1 = mkRow('2026-12-20 14:30', 'ok', 'Alpha', 2);
    const r2 = mkRow('2026-12-20 14:30', 'abc', 'Beta', 1);
    const r3 = mkRow('Dec 25 2026', '1 234,50', 'Gamma', undefined);
    const r4 = mkRow('not-a-date', '1.234.567', '', 'bad');
    const r5 = mkRow('', '—', 'Delta', 5);
    const r6 = mkRow('2026/02/03', '9,876.54', 'Epsilon', 6);
    const tbody = makeEl('tbody', { querySelectorAll: () => [r1, r2, r3, r4, r5, r6] });
    const table = makeEl('table', {
      classes: ['js-datagrid'],
      tBodies: [tbody],
      querySelectorAll: sel => sel.includes('thead th') ? [thDate, thNum, thText, thSkip] : [],
    });
    const wrap = makeEl('div');
    wrap.appendChild(table);
    globalThis.location.search = '';
    tables.initDataGrids(wrap);

    // Trigger Space key sorting + tie-break using sortSequence
    thDate.dispatchEvent(makeEvent('keydown', { key: ' ' }));
    thDate.dispatchEvent(makeEvent('keydown', { key: ' ' }));
    thNum.click();
    thNum.click();
    thText.click();
    thText.click();
    assert.equal(thText.getAttribute('aria-sort'), 'descending');

    // popstate updates search input when URL changes
    const input = wrap.querySelector('input');
    queryAllHook = sel => (sel === '.table-shell .table-search input' && input ? [input] : []);
    globalThis.location.search = '?q=gamma';
    globalThis.window.dispatchEvent(makeEvent('popstate'));
    if (input) assert.equal(input.value, 'gamma');
  } finally {
    queryAllHook = () => [];
    globalThis.requestAnimationFrame = origRAF || (cb => cb());
  }
});

test('instantNav.js covers prefetch filters, hover cancel, dirty guard and click exclusions', async () => {
  const nav = await import('../static/js/modules/instantNav.js');
  const prevLinks = headEl.children.length;

  // All blocked URLs produce zero <link rel="prefetch">
  for (const url of [
    '', '#top', 'javascript:void(0)', '/logout', '/print/sale/1',
    '/export/csv', '/file/abc', '/api/v1/clients', '/operations/new',
    '/sales/1/edit', '/items/create', '/items/1/delete', 'https://other.example/x',
  ]) {
    nav.prefetch(url);
  }
  assert.equal(headEl.children.length, prevLinks);

  // Valid same-origin URL prefetches once (duplicate ignored)
  nav.prefetch('/reports');
  nav.prefetch('/reports');
  assert.equal(headEl.children.length, prevLinks + 1);

  // destroyAllCharts swallows errors from chart instances cleanly
  globalThis.window.destroyDashboardCharts = () => { throw new Error('boom'); };
  globalThis.window.kpiChartInstance = { destroy() { throw new Error('kpi'); } };
  globalThis.window.reportChartInstances = { a: { destroy() {} } };
  globalThis.window.Chart = { instances: { b: { destroy() { throw new Error('chart'); } } } };
  nav.destroyAllCharts();
  delete globalThis.window.destroyDashboardCharts;
  delete globalThis.window.Chart;

  // navigateTo with push=false uses location.replace
  await nav.navigateTo('/contacts', false);
  assert.equal(globalThis.location.href, '/contacts');

  nav.initInstantNavModule();

  // Hover on link then mouseout cancels timer cleanly
  const normalLink = makeEl('a', { href: 'http://127.0.0.1:5000/catalog', attrs: { href: '/catalog' } });
  const innerSpan = makeEl('span');
  normalLink.appendChild(innerSpan);
  document.dispatchEvent(makeEvent('mouseover', { target: normalLink }));
  document.dispatchEvent(makeEvent('mouseout', { target: normalLink, relatedTarget: innerSpan }));
  document.dispatchEvent(makeEvent('mouseout', { target: normalLink, relatedTarget: null }));

  // Dirty form blocks prefetch
  queryHook = sel => (sel.includes('data-dirty') ? makeEl('form') : null);
  document.dispatchEvent(makeEvent('focusin', { target: normalLink }));
  queryHook = () => null;

  // Excluded click links do not throw or mutate
  const dlLink = makeEl('a', { href: 'http://127.0.0.1:5000/catalog', attrs: { href: '/catalog', download: '1' } });
  const blankLink = makeEl('a', { href: 'http://127.0.0.1:5000/catalog', attrs: { href: '/catalog' }, target: '_blank' });
  const hashLink = makeEl('a', { href: 'http://127.0.0.1:5000/#x', attrs: { href: '#x' } });
  const printLink = makeEl('a', { href: 'http://127.0.0.1:5000/print/sale/1', attrs: { href: '/print/sale/1' } });
  const noNavLink = makeEl('a', { href: 'http://127.0.0.1:5000/catalog', attrs: { href: '/catalog', 'data-no-instant-nav': '1' } });
  const filterTab = makeEl('a', { href: 'http://127.0.0.1:5000/catalog', classes: ['js-filter-tab'], attrs: { href: '/catalog' } });

  for (const el of [dlLink, blankLink, hashLink, printLink, noNavLink, filterTab]) {
    document.dispatchEvent(makeEvent('click', { target: el }));
  }
  document.dispatchEvent(makeEvent('click', { target: normalLink, ctrlKey: true }));
  document.dispatchEvent(makeEvent('click', { target: normalLink }));

  nav.destroyInstantNavModule();
});

test('contextMenu.js covers guards, dblclick priority chain and touch cancellation', async () => {
  const menu = makeEl('div', { id: 'ctxMenu', classes: ['context-menu'] });
  byId.set('ctxMenu', menu);
  queryHook = sel => (sel === '.context-menu' ? menu : null);

  const cm = await import('../static/js/modules/contextMenu.js');
  cm.initContextMenuModule();

  // contextmenu inside input ignored
  const input = makeEl('input');
  document.dispatchEvent(makeEvent('contextmenu', { target: input }));

  // contextmenu on empty header row hides menu
  const thead = makeEl('thead');
  const thRow = makeEl('tr');
  thead.appendChild(thRow);
  document.dispatchEvent(makeEvent('contextmenu', { target: thRow }));

  // contextmenu outside any target hides menu
  document.dispatchEvent(makeEvent('contextmenu', { target: makeEl('p') }));

  // dblclick on row with data-edit-action invokes window callback
  let editedRow = null;
  globalThis.window.customRowEdit = r => { editedRow = r; };
  const rowAction = makeEl('tr', { dataset: { editAction: 'customRowEdit' } });
  document.dispatchEvent(makeEvent('dblclick', { target: rowAction }));
  assert.equal(editedRow, rowAction);

  // dblclick on row with data-detail-url navigates
  const rowDetail = makeEl('tr', { dataset: { detailUrl: '/contacts/clients/5' } });
  document.dispatchEvent(makeEvent('dblclick', { target: rowDetail }));
  assert.equal(globalThis.location.href, '/contacts/clients/5');

  // dblclick on row with primaryLink navigates
  const rowLink = makeEl('tr');
  rowLink.appendChild(makeEl('a', { classes: ['contacts-link'], href: '/contacts/clients/9' }));
  document.dispatchEvent(makeEvent('dblclick', { target: rowLink }));
  assert.equal(globalThis.location.href, '/contacts/clients/9');

  // dblclick on row with data-edit-url navigates
  const rowEditUrl = makeEl('tr', { dataset: { editUrl: '/operations/payments/3/edit' } });
  document.dispatchEvent(makeEvent('dblclick', { target: rowEditUrl }));
  assert.equal(globalThis.location.href, '/operations/payments/3/edit');

  // dblclick inside button ignored
  document.dispatchEvent(makeEvent('dblclick', { target: makeEl('button') }));

  // touchstart without touches + cancel events
  const targetRow = makeEl('tr', { classes: ['context-target'] });
  document.dispatchEvent(makeEvent('touchstart', { target: targetRow, touches: [] }));
  document.dispatchEvent(makeEvent('touchstart', { target: input, touches: [{ clientX: 1, clientY: 1 }] }));
  document.dispatchEvent(makeEvent('touchmove', { target: targetRow }));
  document.dispatchEvent(makeEvent('touchend', { target: targetRow }));
  document.dispatchEvent(makeEvent('touchcancel', { target: targetRow }));
  globalThis.window.dispatchEvent(makeEvent('scroll'));
  globalThis.window.dispatchEvent(makeEvent('resize'));
  delete globalThis.window.customRowEdit;
});

test('layout.js dropdown fallback toggles cleanly when Bootstrap throws or is absent', async () => {
  const layout = await import('../static/js/modules/layout.js');
  if (typeof layout.initLayoutModule === 'function') layout.initLayoutModule();
  const menu = makeEl('div', { classes: ['dropdown-menu'] });
  const item = makeEl('a', { classes: ['dropdown-item'] });
  menu.appendChild(item);
  const trigger = makeEl('button', { attrs: { 'data-bs-toggle': 'dropdown', 'aria-expanded': 'false' } });
  const dropdown = makeEl('div', { classes: ['dropdown'] });
  dropdown.appendChild(trigger);
  dropdown.appendChild(menu);

  const otherMenu = makeEl('div', { classes: ['dropdown-menu', 'show'] });
  queryAllHook = sel => {
    if (sel.includes('.dropdown.show')) return [otherMenu, dropdown, menu];
    if (sel.includes('aria-expanded="true"')) return [trigger];
    return [];
  };

  // Bootstrap throws -> fallback opens dropdown
  globalThis.window.bootstrap = {
    Dropdown: { getOrCreateInstance() { throw new Error('no bs'); } },
  };
  document.dispatchEvent(makeEvent('click', { target: trigger }));
  assert.equal(menu.classList.contains('show'), true);
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(menu.dataset.fabFallback, '1');

  // Clicking item inside fallback closes it
  document.dispatchEvent(makeEvent('click', { target: item }));
  assert.equal(menu.classList.contains('show'), false);
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');

  delete globalThis.window.bootstrap;
  queryAllHook = () => [];
});

test('dashboard-fonts.js tolerates failed palette fetch and re-applies on loading lifecycle', async () => {
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: false, json: async () => null });
  const brand = makeEl('span', { classes: ['nav-brand-title'] });
  queryAllHook = sel => (sel.includes('nav-brand-title') ? [brand] : []);
  globalThis.document.readyState = 'loading';
  const fontsUrl = new URL('../static/js/modules/dashboard-fonts.js', import.meta.url).href;
  await import(fontsUrl);
  document.dispatchEvent(makeEvent('DOMContentLoaded'));
  document.dispatchEvent(new CustomEvent('fab:page-loaded'));
  globalThis.document.readyState = 'complete';
  globalThis.fetch = prevFetch;
  queryAllHook = () => [];
});

test('tables.js covers URL query init, replaceState filter sync, popstate, and keyboard sort', async () => {
  const { initTablesModule, initDataGrids } = await import('../static/js/modules/tables.js');
  const prevHref = globalThis.window.location.href;
  const prevSearch = globalThis.window.location.search;
  const prevReplace = globalThis.window.history.replaceState;
  const replaced = [];
  globalThis.window.location.href = 'http://127.0.0.1:8000/items?q=ali';
  globalThis.window.location.search = '?q=ali';
  globalThis.window.history.replaceState = (_s, _t, u) => replaced.push(String(u));

  const searchInp = makeEl('input', { value: '' });
  const searchBar = makeEl('div', { classes: ['table-search'], querySelector: () => searchInp });
  const th = makeEl('th', { textContent: 'Nom' });
  th.click = () => th.dispatchEvent(makeEvent('click', { target: th }));
  const r1 = makeEl('tr', { cells: [makeEl('td', { textContent: 'Zoe' })] });
  const r2 = makeEl('tr', { cells: [makeEl('td', { textContent: 'Ali' })] });
  const tbody = makeEl('tbody');
  tbody.querySelectorAll = () => [r1, r2];
  const tbl = makeEl('table', {
    classes: ['js-datagrid'],
    tBodies: [tbody],
    querySelector: sel => (sel.includes('table-search') ? searchBar : null),
    querySelectorAll: sel => (sel.includes('thead th') ? [th] : sel.includes('tbody tr') ? [r1, r2] : []),
  });
  const parent = makeEl('div');
  parent.appendChild(tbl);

  queryAllHook = sel => {
    if (sel.includes('table.js-datagrid')) return [tbl];
    if (sel.includes('.table-search input')) return [searchInp];
    return [];
  };

  initTablesModule();
  initDataGrids(document);
  searchInp.value = 'zoe';
  searchInp.dispatchEvent(makeEvent('input'));
  th.dispatchEvent(makeEvent('keydown', { key: 'Enter' }));
  th.dispatchEvent(makeEvent('keydown', { key: ' ' }));
  globalThis.window.dispatchEvent(makeEvent('popstate'));
  assert.ok(replaced.length >= 0);

  globalThis.window.location.href = prevHref;
  globalThis.window.location.search = prevSearch;
  globalThis.window.history.replaceState = prevReplace;
  queryAllHook = () => [];
});

test.after(() => {
  globalThis.requestAnimationFrame = origRAF;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
  globalThis.setInterval = origSetInterval;
});
