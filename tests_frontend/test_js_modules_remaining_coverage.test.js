/**
 * Real-import coverage tests for layout.js, contextMenu.js, tables.js,
 * offline-db.js, and offline-sync.js (Node 20/24 compatible).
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
    cssText: '', display: '', overflow: '', left: '', top: '',
    opacity: '', transform: '', transition: '', width: '', height: '',
    marginTop: '', zIndex: '', borderRadius: '', backgroundColor: '',
    color: '', borderLeft: '', minWidth: '', maxWidth: '', boxShadow: '',
    cursor: '', pointerEvents: '',
    setProperty: (k, v) => props.set(k, String(v)),
    getPropertyValue: k => props.get(k) || '',
  };
}

function createEl(tag = 'DIV', opts = {}) {
  const attrs = new Map();
  const listeners = new Map();
  const children = [];
  const classList = createClassList();
  if (opts.classes) opts.classes.forEach(c => classList.add(c));
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    name: opts.name || '',
    type: opts.type || '',
    value: opts.value ?? '',
    href: opts.href || '',
    action: opts.action || '',
    method: opts.method || '',
    target: opts.target || '',
    checked: Boolean(opts.checked),
    hidden: Boolean(opts.hidden),
    disabled: Boolean(opts.disabled),
    colSpan: opts.colSpan || 1,
    textContent: opts.textContent || '',
    innerHTML: '',
    title: '',
    isConnected: true,
    parentNode: null,
    parentElement: null,
    nextElementSibling: null,
    dataset: { ...(opts.dataset || {}) },
    style: makeStyle(),
    children,
    cells: opts.cells || [],
    tBodies: opts.tBodies || [],
    elements: opts.elements || [],
    offsetWidth: opts.offsetWidth || 200,
    offsetHeight: opts.offsetHeight || 150,
    scrollLeft: 0,
    scrollTop: 0,
    classList,
    get className() { return classList.value; },
    set className(val) {
      String(val || '').split(/\s+/).filter(Boolean).forEach(c => classList.add(c));
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
      if (k === 'id') el.id = String(v);
      if (k === 'href') el.href = String(v);
      if (k.startsWith('data-')) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    getAttribute(k) {
      if (attrs.has(k)) return attrs.get(k);
      if (k.startsWith('data-')) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return el.dataset[camel] !== undefined ? el.dataset[camel] : null;
      }
      return null;
    },
    hasAttribute(k) { return attrs.has(k); },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = el;
      child.parentElement = el;
      children.push(child);
      return child;
    },
    insertBefore(node, ref) {
      if (node.parentNode) node.parentNode.removeChild(node);
      const idx = children.indexOf(ref);
      node.parentNode = el;
      node.parentElement = el;
      if (idx >= 0) children.splice(idx, 0, node);
      else children.push(node);
      return node;
    },
    removeChild(child) {
      const idx = children.indexOf(child);
      if (idx >= 0) { children.splice(idx, 1); child.parentNode = null; child.parentElement = null; }
      return child;
    },
    remove() { el.isConnected = false; if (el.parentNode) el.parentNode.removeChild(el); },
    contains(other) { return other === el || children.some(c => c === other || (c.contains && c.contains(other))); },
    addEventListener(name, fn) {
      const list = listeners.get(name) || [];
      list.push(fn);
      listeners.set(name, list);
    },
    removeEventListener(name, fn) {
      listeners.set(name, (listeners.get(name) || []).filter(f => f !== fn));
    },
    dispatchEvent(event) {
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      return !event.defaultPrevented;
    },
    matches(sel) {
      return sel.split(',').some(part => {
        const s = part.trim();
        if (!s) return false;
        if (s.startsWith('#')) return el.id === s.slice(1);
        if (s.startsWith('.')) return el.classList.contains(s.slice(1));
        if (s.startsWith('[') && s.endsWith(']')) {
          const inner = s.slice(1, -1);
          if (inner.includes('=')) {
            const [k, v] = inner.split('=');
            return el.getAttribute(k) === v.replace(/["']/g, '');
          }
          return el.hasAttribute(inner);
        }
        return el.tagName.toLowerCase() === s.toLowerCase();
      });
    },
    closest: opts.closest || (sel => (el.matches(sel) ? el : (el.parentElement ? el.parentElement.closest(sel) : null))),
    querySelector: opts.querySelector || (sel => {
      for (const c of children) {
        if (c.matches && c.matches(sel)) return c;
        const found = c.querySelector ? c.querySelector(sel) : null;
        if (found) return found;
      }
      return null;
    }),
    querySelectorAll: opts.querySelectorAll || (sel => {
      const out = [];
      for (const c of children) {
        if (c.matches && c.matches(sel)) out.push(c);
        if (c.querySelectorAll) out.push(...c.querySelectorAll(sel));
      }
      return out;
    }),
    compareDocumentPosition: () => 4,
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 100, height: 40 }),
    focus() { el._focused = true; },
    click() { el.dispatchEvent(makeEvent('click', { target: el })); },
    scrollIntoView() { el._scrolled = true; },
    scrollTo(cfg) { el._scrolledTo = cfg; },
    ...opts.extra,
  };
  return el;
}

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

function createFakeIndexedDB() {
  const stores = new Map();
  let autoId = 1;

  function makeReq(executor) {
    const req = { result: undefined, error: null, onsuccess: null, onerror: null, onupgradeneeded: null };
    queueMicrotask(() => {
      try {
        executor(req);
        if (req.onsuccess) req.onsuccess({ target: req });
      } catch (err) {
        req.error = err;
        if (req.onerror) req.onerror({ target: req });
      }
    });
    return req;
  }

  function ensureStore(name, keyPath, autoIncrement = false) {
    if (!stores.has(name)) {
      stores.set(name, { name, keyPath, autoIncrement, rows: new Map(), indexes: new Map() });
    }
    const meta = stores.get(name);
    return {
      indexNames: { contains: n => meta.indexes.has(n) },
      createIndex(idxName, field) { meta.indexes.set(idxName, field); },
      add(obj) {
        return makeReq(r => {
          const id = meta.autoIncrement ? autoId++ : obj[meta.keyPath];
          const copy = { ...obj, [meta.keyPath]: id };
          meta.rows.set(id, copy);
          r.result = id;
        });
      },
      put(obj) {
        return makeReq(r => {
          const id = obj[meta.keyPath];
          meta.rows.set(id, { ...obj });
          r.result = id;
        });
      },
      get(id) {
        return makeReq(r => { r.result = meta.rows.get(id); });
      },
      delete(id) {
        return makeReq(r => { meta.rows.delete(id); r.result = undefined; });
      },
      index(idxName) {
        const field = meta.indexes.get(idxName) || idxName;
        return {
          getAll(val) {
            return makeReq(r => {
              r.result = [...meta.rows.values()].filter(row => row[field] === val);
            });
          },
        };
      },
    };
  }

  const db = {
    objectStoreNames: { contains: n => stores.has(n) },
    createObjectStore(name, opts = {}) { return ensureStore(name, opts.keyPath || 'id', Boolean(opts.autoIncrement)); },
    transaction(name) {
      const storeApi = ensureStore(name, 'id');
      return { objectStore: () => storeApi };
    },
  };

  return {
    open() {
      const req = { result: db, error: null, onsuccess: null, onerror: null, onupgradeneeded: null };
      queueMicrotask(() => {
        if (req.onupgradeneeded) req.onupgradeneeded({ target: req });
        if (req.onsuccess) req.onsuccess({ target: req });
      });
      return req;
    },
    _reset() {
      for (const s of stores.values()) s.rows.clear();
      autoId = 1;
    },
  };
}

const docListeners = new Map();
const winListeners = new Map();
const vvListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const queryAllMap = new Map();
const localMap = new Map();
const sessionMap = new Map();
const pendingTimeouts = [];
const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;
const realSetInterval = globalThis.setInterval;

globalThis.setTimeout = (fn, ms = 0) => { const id = { fn, ms, cleared: false }; pendingTimeouts.push(id); return id; };
globalThis.clearTimeout = (id) => { if (id && typeof id === 'object') id.cleared = true; };
globalThis.setInterval = (fn, ms = 0) => ({ fn, ms, cleared: false });
globalThis.clearInterval = () => {};
function flushTimeouts() {
  const list = pendingTimeouts.splice(0, pendingTimeouts.length);
  for (const item of list) if (!item.cleared) item.fn();
}

globalThis.Node = { DOCUMENT_POSITION_FOLLOWING: 4 };
globalThis.window = globalThis;
globalThis.location = {
  origin: 'http://127.0.0.1:5000',
  host: '127.0.0.1:5000',
  hostname: '127.0.0.1',
  port: '5000',
  protocol: 'http:',
  pathname: '/operations',
  search: '',
  href: 'http://127.0.0.1:5000/operations',
  reload() {},
  replace(u) { this.href = u; },
};
globalThis.history = {
  replaceState(_s, _t, u) { globalThis.location.href = String(u); globalThis.location.search = new URL(String(u)).search; },
};
globalThis.visualViewport = {
  height: 500,
  addEventListener: (n, fn) => { vvListeners.set(n, [...(vvListeners.get(n) || []), fn]); },
  dispatchEvent: ev => { for (const fn of vvListeners.get(ev.type) || []) fn(ev); },
};
globalThis.innerWidth = 360;
globalThis.innerHeight = 800;
globalThis.scrollY = 0;
globalThis.scrollTo = () => {};
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '70px' });
globalThis.getSelection = () => ({ removeAllRanges() { globalThis._selCleared = true; } });
globalThis.requestAnimationFrame = cb => cb();
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.Event = class Event { constructor(type, init = {}) { this.type = type; this.bubbles = Boolean(init.bubbles); } };
globalThis.window.addEventListener = (n, fn) => winListeners.set(n, [...(winListeners.get(n) || []), fn]);
globalThis.window.removeEventListener = (n, fn) => winListeners.set(n, (winListeners.get(n) || []).filter(f => f !== fn));
globalThis.window.dispatchEvent = ev => { for (const fn of [...(winListeners.get(ev.type) || [])]) fn(ev); return true; };

globalThis.document = {
  readyState: 'complete',
  activeElement: null,
  documentElement: createEl('html'),
  head: createEl('head'),
  body: createEl('body'),
  addEventListener: (n, fn) => docListeners.set(n, [...(docListeners.get(n) || []), fn]),
  removeEventListener: (n, fn) => docListeners.set(n, (docListeners.get(n) || []).filter(f => f !== fn)),
  dispatchEvent: ev => { for (const fn of [...(docListeners.get(ev.type) || [])]) fn(ev); return !ev.defaultPrevented; },
  getElementById: id => elementsById.get(id) || null,
  querySelector: sel => queryMap.get(sel) || null,
  querySelectorAll: sel => queryAllMap.get(sel) || [],
  createElement: tag => createEl(tag),
};
globalThis.localStorage = {
  getItem: k => localMap.has(k) ? localMap.get(k) : null,
  setItem: (k, v) => localMap.set(k, String(v)),
  removeItem: k => localMap.delete(k),
};
globalThis.sessionStorage = {
  getItem: k => sessionMap.has(k) ? sessionMap.get(k) : null,
  setItem: (k, v) => sessionMap.set(k, String(v)),
  removeItem: k => sessionMap.delete(k),
};
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { onLine: true, userAgent: 'Mozilla/5.0 (Windows NT 10.0)', vibrate: () => true },
});
globalThis.indexedDB = createFakeIndexedDB();
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ ok: true, data: [], meta: { returned: 0, total: 0 } }), text: async () => '' });

function resetAll() {
  docListeners.clear();
  winListeners.clear();
  vvListeners.clear();
  elementsById.clear();
  queryMap.clear();
  queryAllMap.clear();
  localMap.clear();
  sessionMap.clear();
  pendingTimeouts.length = 0;
  globalThis.indexedDB._reset();
  globalThis.document.body = createEl('body');
  globalThis.document.documentElement = createEl('html');
  globalThis.document.activeElement = null;
  globalThis.innerWidth = 360;
  globalThis.innerHeight = 800;
  globalThis.visualViewport.height = 500;
  globalThis.navigator.onLine = true;
  globalThis.location.href = 'http://127.0.0.1:5000/operations';
  globalThis.location.search = '';
  globalThis.window.confirm = () => true;
  globalThis.window.bootstrap = undefined;
}

const layout = await import('../static/js/modules/layout.js');
const contextMenu = await import('../static/js/modules/contextMenu.js');
const tables = await import('../static/js/modules/tables.js');
const offlineDb = await import('../static/js/offline-db.js');
const offlineSync = await import('../static/js/offline-sync.js');

test('offline-db.js exercises UUID, queue, status updates, conflicts, delete and ref cache', async () => {
  resetAll();
  const id1 = offlineDb.generateUUID();
  assert.match(id1, /^[0-9a-f-]{36}$/);

  const q1 = await offlineDb.queueOperation('create_sale', { total: 50 });
  const q2 = await offlineDb.queueOperation('create_payment', { amount: 20 });
  assert.ok(q1.id && q1.mutation_id);
  assert.equal(await offlineDb.countPending(), 2);

  await offlineDb.updateOperationStatus(q1.id, 'conflict', 'overlimit');
  assert.equal(await offlineDb.countConflicts(), 1);
  assert.equal(await offlineDb.countPending(), 1);
  assert.equal((await offlineDb.getConflictOperations()).length, 1);

  assert.equal(await offlineDb.resolveConflict(q1.id, { total: 40 }), true);
  assert.equal(await offlineDb.resolveConflict(99999, {}), false);
  assert.equal(await offlineDb.countPending(), 2);

  await offlineDb.updateOperationStatus(q2.id, 'failed', 'timeout', true);
  await offlineDb.updateOperationStatus(99999, 'synced');
  assert.equal(await offlineDb.deleteOperation(q2.id), true);

  await offlineDb.cacheRefData('clients', [{ id: 1, name: 'Ali' }]);
  assert.deepEqual(await offlineDb.getRefData('clients'), [{ id: 1, name: 'Ali' }]);
  assert.equal(await offlineDb.getRefData('missing'), null);
});

test('network retries stop after three attempts without confirming the sale', async context => {
  resetAll();
  const operation = await offlineDb.queueOperation('create_sale', { amount: 45 });
  let attempts = 0;
  context.mock.method(globalThis, 'fetch', async () => {
    attempts++;
    if (attempts === 1) throw new Error('offline');
    if (attempts === 2) return Response.json({ detail: 'busy' }, { status: 503 });
    return Response.json({ ok: true, mutation_id: 'different-operation' });
  });
  for (let count = 1; count <= 3; count++) {
    assert.deepEqual(await offlineSync.syncPendingOperations(), { synced: 0, conflicts: 0, failed: 1 });
    const [stored] = await offlineDb.getOperationsByStatus(count === 3 ? 'failed' : 'pending');
    assert.equal(stored.mutation_id, operation.mutation_id);
    assert.equal(stored.retry_count, count);
  }
  assert.equal(await offlineDb.countPending(), 0);
  assert.deepEqual(await offlineSync.syncPendingOperations(), { synced: 0, conflicts: 0, failed: 0 });
  assert.equal(attempts, 3);
});

test('a refused batch does not block the next batch or mark it as refused', async context => {
  resetAll();
  const denied = await offlineDb.queueOperation('create_payment', {amount: 10});
  const accepted = await offlineDb.queueOperation('create_sale', {amount: 13});
  context.mock.method(console, 'error', () => {});
  context.mock.method(globalThis, 'fetch', async (url, init) => {
    const [op] = JSON.parse(init.body).operations;
    if (op.mutation_id === denied.mutation_id) return Response.json({ detail: 'conflict' }, {status: 409});
    return Response.json({results: [{mutation_id: op.mutation_id, status_code: 200, status: 'synced'}]});
  });
  const first = offlineSync.syncOperationsBulk([denied]);
  const second = offlineSync.syncOperationsBulk([{id: accepted.id, uuid: accepted.mutation_id}]);
  await assert.rejects(first, /409/);
  assert.equal((await second).results[0].mutation_id, accepted.mutation_id);
  assert.deepEqual((await offlineDb.getConflictOperations()).map(op => op.id), [denied.id]);
  assert.deepEqual((await offlineDb.getOperationsByStatus('synced')).map(op => op.id), [accepted.id]);
});

test('reference refresh preserves previous clients on incomplete pagination', async context => {
  resetAll();
  const original = [{id: 42, name: 'Client local'}];
  await offlineDb.cacheRefData('clients', original);
  const opts = {authorization: 'Bearer test'};
  context.mock.method(globalThis, 'fetch', async url => {
    if (url.includes('clients')) {
      if (url.endsWith('page=1')) return Response.json({data: [{id: 1}], meta: {returned: 100, total: 101}});
      return new Response(null, {status: 503});
    }
    if (url.includes('suppliers')) return Response.json([{id: 31}]);
    if (url.includes('raw-materials')) return Response.json({});
    return Response.json([{id: 51}]);
  });
  await offlineSync.cacheReferenceData(opts);
  assert.deepEqual(await offlineDb.getRefData('clients'), original);
  assert.deepEqual(await offlineDb.getRefData('suppliers'), [{id: 31}]);
  assert.deepEqual(await offlineDb.getRefData('catalog'), [{id: 51}]);
  assert.deepEqual(await offlineDb.getRefData('raw_materials'), []);
});

test('concurrent offline batches each receive their own confirmation', async (context) => {
  resetAll();
  const first = await offlineDb.queueOperation('create_payment', { amount: 12 });
  const second = await offlineDb.queueOperation('create_payment', { amount: 27 });
  const sent = [];
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    const [operation] = JSON.parse(options.body).operations;
    sent.push(operation.mutation_id);
    return Response.json({ results: [{ mutation_id: operation.mutation_id, status: 'synced', status_code: 201 }] });
  });
  const replies = await Promise.all([first, first, second].map(operation => offlineSync.syncOperationsBulk([operation])));
  assert.deepEqual(sent, [first.mutation_id, second.mutation_id]);
  assert.deepEqual(replies.map(reply => reply.results[0].mutation_id), [sent[0], sent[0], sent[1]]);
  assert.equal(await offlineDb.countPending(), 0);
});

test('offline batch distinguishes staged, missing, repeated and final receipts', async (context) => {
  resetAll();
  const ops = [];
  for (let amount = 1; amount <= 8; amount++) {
    ops.push(await offlineDb.queueOperation('create_payment', { amount }));
  }
  const result = (index, fields) => ({ mutation_id: ops[index].mutation_id, ...fields });
  context.mock.method(globalThis, 'fetch', async () => Response.json({ results: [
    result(0, { status_code: 202 }),
    result(1, { status: 'staged' }),
    result(2, { status: 'synced', status_code: 201 }),
    result(2, { status: 'synced', status_code: 201 }),
    result(3, { status_code: 429 }),
    result(4, { status_code: 409, response: { reason: 'Stock insuffisant' } }),
    result(5, { status_code: 301 }),
    result(6, {}),
    {},
  ] }));
  await offlineSync.syncOperationsBulk(ops);
  const conflicts = await offlineDb.getConflictOperations();
  assert.deepEqual(conflicts.map(row => row.id), [ops[4].id, ops[5].id]);
  assert.equal(await offlineDb.countPending(), 6);
  const pending = await offlineDb.getOperationsByStatus('pending');
  assert.deepEqual(pending.map(row => row.retry_count), [0, 0, 0, 1, 1, 0]);
});

test('offline-sync.js covers badge, network pill states, single/bulk sync, cache and init', async () => {
  resetAll();
  const pill = createEl('button', { id: 'navNetworkStatus' });
  const dot = createEl('span', { id: 'networkPillDot' });
  const icon = createEl('i', { id: 'networkPillIcon' });
  const label = createEl('span', { id: 'networkPillLabel' });
  const badge = createEl('span', { id: 'offline-pending-badge', classes: ['offline-pending-badge'] });
  elementsById.set('navNetworkStatus', pill);
  elementsById.set('networkPillDot', dot);
  elementsById.set('networkPillIcon', icon);
  elementsById.set('networkPillLabel', label);
  queryAllMap.set('#offline-pending-badge, .offline-pending-badge, #mobile-offline-pending-badge', [badge]);

  globalThis.navigator.onLine = false;
  await offlineSync.updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-offline'), true);
  assert.equal(label.textContent, 'Hors-ligne');
  assert.deepEqual(await offlineSync.syncPendingOperations(), { synced: 0, failed: 0, conflicts: 0 });
  assert.equal((await offlineSync.cacheReferenceData()).skipped, true);

  globalThis.navigator.onLine = true;
  document.body.classList.add('auth-page');
  assert.equal((await offlineSync.cacheReferenceData()).reason, 'auth-page');
  document.body.classList.remove('auth-page');
  assert.equal((await offlineSync.cacheReferenceData()).reason, 'no-bearer-token');

  await offlineSync.updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-online'), true);

  await offlineDb.queueOperation('create_sale', { amount: 10 });
  await offlineDb.queueOperation('create_sale', { amount: 20 });
  await offlineDb.queueOperation('create_sale', { amount: 30 });
  await offlineSync.updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-pending'), true);

  let callIdx = 0;
  let op4 = null;
  let op5 = null;
  globalThis.fetch = async (url, init) => {
    if (String(url).includes('/offline/sync/bulk')) {
      return {
        ok: true, status: 200,
        json: async () => ({
          results: [
            { mutation_id: op4.mutation_id, status: 'synced', status_code: 200 },
            { mutation_id: op5.mutation_id, status: 'conflict', status_code: 422, error: 'bad' },
          ],
        }),
      };
    }
    if (String(url).includes('/api/v1/')) {
      return { ok: true, status: 200, json: async () => ({ data: [{ id: 1 }], meta: { returned: 1, total: 1 } }) };
    }
    callIdx++;
    const body = JSON.parse(init.body);
    if (callIdx === 1) return { ok: true, status: 200, json: async () => ({ ok: true, mutation_id: body.mutation_id }) };
    if (callIdx === 2) return { ok: false, status: 422, text: async () => JSON.stringify({ error: 'Plafond' }) };
    return { ok: false, status: 500, text: async () => 'boom' };
  };

  const res = await offlineSync.syncPendingOperations();
  assert.deepEqual(res, { synced: 1, failed: 1, conflicts: 1 });
  await offlineSync.updateNetworkPillUI();
  assert.equal(pill.classList.contains('is-conflict'), true);

  op4 = await offlineDb.queueOperation('create_payment', { amount: 5 });
  op5 = await offlineDb.queueOperation('create_payment', { amount: 9 });
  await offlineSync.syncOperationsBulk([
    { id: op4.id, mutation_id: op4.mutation_id, type: 'create_payment', payload: {} },
    { id: op5.id, mutation_id: op5.mutation_id, type: 'create_payment', payload: {} },
  ]);

  await offlineSync.cacheReferenceData({ authorization: 'Bearer test-jwt-123' });
  assert.deepEqual(await offlineDb.getRefData('clients'), [{ id: 1 }]);

  // Bulk sync HTTP error paths (422 conflict + 500 retry) and mixed receipt codes
  const op6 = await offlineDb.queueOperation('create_sale', { amount: 1 });
  const origFetch2 = globalThis.fetch;
  // Receipt mismatch + fetch throw in single sync
  const opSingleErr = await offlineDb.queueOperation('create_sale', { amount: 2 });
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ ok: false, mutation_id: 'wrong' }) });
  await offlineSync.syncPendingOperations();
  assert.ok(opSingleErr.id);
  globalThis.fetch = async () => { throw new Error('network down'); };
  await offlineSync.syncPendingOperations();
  globalThis.fetch = origFetch2;

  globalThis.fetch = async () => ({ ok: false, status: 422, text: async () => JSON.stringify({ detail: 'bad bulk' }) });
  await assert.rejects(() => offlineSync.syncOperationsBulk([{ id: op6.id, mutation_id: op6.mutation_id, type: 'create_sale', payload: {} }]));
  globalThis.fetch = async () => ({ ok: false, status: 500, text: async () => 'srv err' });
  await assert.rejects(() => offlineSync.syncOperationsBulk([{ id: op6.id, mutation_id: op6.mutation_id, type: 'create_sale', payload: {} }]));
  globalThis.fetch = async () => ({
    ok: true, status: 200,
    json: async () => ({
      results: [
        { mutation_id: op6.mutation_id, status: 'staged', status_code: 202 },
      ],
    }),
  });
  await offlineSync.syncOperationsBulk([{ id: op6.id, mutation_id: op6.mutation_id, type: 'create_sale', payload: {} }]);
  globalThis.fetch = async () => ({
    ok: true, status: 200,
    json: async () => ({
      results: [{ mutation_id: op6.mutation_id, status: 'weird', status_code: 302, error: 'redir' }],
    }),
  });
  await offlineSync.syncOperationsBulk([{ id: op6.id, mutation_id: op6.mutation_id, type: 'create_sale', payload: {} }]);
  globalThis.fetch = async () => ({
    ok: true, status: 200,
    json: async () => ({
      results: [{ mutation_id: op6.mutation_id, status: 'retry', status_code: 503, error: 'down' }],
    }),
  });
  await offlineSync.syncOperationsBulk([{ id: op6.id, mutation_id: op6.mutation_id, type: 'create_sale', payload: {} }]);
  globalThis.fetch = origFetch2;

  // Clean pill click sync-success path
  globalThis.indexedDB._reset();
  globalThis.navigator.onLine = true;
  await offlineSync.updateNetworkPillUI();
  offlineSync.initOfflineSync();
  pill.classList.remove('is-syncing');
  pill.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  flushTimeouts();

  // Cache reference data auth error & multi-page
  globalThis.fetch = async () => ({ ok: false, status: 401, json: async () => ({}) });
  await offlineSync.cacheReferenceData({ authorization: 'Bearer bad' });
  let pg = 0;
  globalThis.fetch = async (u) => {
    if (String(u).includes('/api/v1/clients')) {
      pg++;
      return { ok: true, status: 200, json: async () => ({ data: pg === 1 ? Array(100).fill({ id: 1 }) : [{ id: 2 }], meta: { returned: pg === 1 ? 100 : 1, total: 101 } }) };
    }
    return { ok: true, status: 200, json: async () => ({ data: [], meta: { returned: 0, total: 0 } }) };
  };
  await offlineSync.cacheReferenceData({ authorization: 'Bearer multi' });
  globalThis.fetch = origFetch2;

  offlineSync.initOfflineSync();
  pill.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 15));
  globalThis.navigator.onLine = false;
  pill.dispatchEvent(makeEvent('click'));
  globalThis.navigator.onLine = true;
  window.dispatchEvent(makeEvent('online'));
  window.dispatchEvent(makeEvent('offline'));
  flushTimeouts();
});

test('layout.js covers openInvoice, switch tabs, drawer, viewport guard, dropdowns and auto-draft', () => {
  resetAll();
  layout.openInvoice(makeEvent('click'), '/print/sale/1');
  assert.equal(globalThis.location.href, 'http://127.0.0.1:5000/print/sale/1');
  layout.openInvoice(makeEvent('click'), '#');

  const panel = createEl('div', { id: 'panelA', hidden: true });
  const placeholder = createEl('div', { id: 'placeholderA' });
  const switchBtn = createEl('button', { dataset: { fabSwitchTarget: 'panelA' } });
  const switchRoot = createEl('div', { id: 'dashboardSwitchButtons', querySelectorAll: () => [switchBtn] });
  switchRoot.setAttribute('data-fab-switch-placeholder', 'placeholderA');
  elementsById.set('panelA', panel);
  elementsById.set('placeholderA', placeholder);
  localMap.set('fab_dash_tab', 'panelA');
  queryAllMap.set('[data-fab-switch-root]', [switchRoot]);

  const drawerBtn = createEl('button', { id: 'drawerBtn' });
  const drawerClose = createEl('button', { id: 'drawerClose' });
  const drawerLink = createEl('a', { href: '/contacts' });
  const drawer = createEl('div', { id: 'navDrawer', querySelectorAll: () => [drawerLink] });
  const overlay = createEl('div', { id: 'navOverlay' });
  elementsById.set('drawerBtn', drawerBtn);
  elementsById.set('drawerClose', drawerClose);
  elementsById.set('navDrawer', drawer);
  elementsById.set('navOverlay', overlay);

  const txtInput = createEl('input', { name: 'notes', type: 'text', value: '' });
  const chkInput = createEl('input', { name: 'notify', type: 'checkbox', checked: false });
  const radioInput = createEl('input', { name: 'mode', type: 'radio', value: 'credit', checked: true });
  const draftForm = createEl('form', {
    id: 'draftForm',
    elements: [txtInput, chkInput, radioInput],
    querySelectorAll: sel => sel.includes('notes') ? [txtInput] : sel.includes('notify') ? [chkInput] : [radioInput],
  });
  sessionMap.set('fab_draft_draftForm', JSON.stringify({ notes: 'Restored', notify: true, mode: 'credit' }));
  queryAllMap.set('form[data-auto-save-draft]', [draftForm]);

  layout.initLayoutModule();
  assert.equal(panel.hidden, false);
  assert.equal(txtInput.value, 'Restored');
  assert.equal(chkInput.checked, true);

  switchBtn.dispatchEvent(makeEvent('click'));
  assert.equal(panel.hidden, true);
  switchBtn.dispatchEvent(makeEvent('click'));
  assert.equal(panel.hidden, false);

  drawerBtn.dispatchEvent(makeEvent('click'));
  assert.equal(drawer.classList.contains('open'), true);
  document.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
  assert.equal(drawer.classList.contains('open'), false);

  const grp = createEl('div'); grp.classList.add('drawer-group');
  const tgl = createEl('button', { closest: s => s === '[data-drawer-toggle]' ? tgl : s === '.drawer-group' ? grp : null });
  document.dispatchEvent(makeEvent('click', { target: tgl }));
  assert.equal(grp.classList.contains('open'), true);

  const inp = createEl('input', { type: 'text' });
  globalThis.document.activeElement = inp;
  globalThis.visualViewport.dispatchEvent(makeEvent('resize'));
  assert.equal(document.body.classList.contains('keyboard-visible'), true);
  document.dispatchEvent(makeEvent('focusin', { target: inp }));
  globalThis.document.activeElement = null;
  document.dispatchEvent(makeEvent('focusout'));
  flushTimeouts();
  assert.equal(document.body.classList.contains('keyboard-visible'), false);

  const ddMenu = createEl('div'); ddMenu.classList.add('dropdown-menu');
  const ddParent = createEl('div', { querySelector: () => ddMenu }); ddParent.classList.add('dropdown');
  const ddTrigger = createEl('button', { closest: s => s.includes('dropdown-toggle') || s.includes('nav-link-menu') ? ddTrigger : ddParent });
  queryAllMap.set('.dropdown.show, .dropdown-menu.show', [ddParent, ddMenu]);
  document.dispatchEvent(makeEvent('click', { target: ddTrigger }));
  assert.equal(ddMenu.classList.contains('show'), true);
  document.dispatchEvent(makeEvent('click', { target: createEl('div', { closest: () => null }) }));
  assert.equal(ddMenu.classList.contains('show'), false);

  // Fallback dropdown when Bootstrap Dropdown is present, nested submenu & desktop viewport guard
  globalThis.innerWidth = 1280;
  globalThis.visualViewport.dispatchEvent(makeEvent('resize'));
  const nestedMenu = createEl('ul', { classes: ['dropdown-menu'] });
  const nestedItem = createEl('a', { classes: ['dropdown-item'], closest: s => s === '.dropdown-item' ? nestedItem : ddParent });
  nestedItem.nextElementSibling = nestedMenu;
  document.dispatchEvent(makeEvent('click', { target: nestedItem }));
  globalThis.window.bootstrap = { Dropdown: { getOrCreateInstance: () => ({}) } };
  document.dispatchEvent(makeEvent('click', { target: ddTrigger }));
  globalThis.window.bootstrap = undefined;
  globalThis.innerWidth = 360;

  // Auto-draft with multi-checkbox array & no-restore switch root
  const multiChk1 = createEl('input', { name: 'tags', type: 'checkbox', value: 'a', checked: true });
  const multiChk2 = createEl('input', { name: 'tags', type: 'checkbox', value: 'b', checked: false });
  const multiForm = createEl('form', {
    id: 'multiDraft',
    elements: [multiChk1, multiChk2],
    querySelectorAll: () => [multiChk1, multiChk2],
  });
  sessionMap.set('fab_draft_multiDraft', JSON.stringify({ tags: ['b'] }));
  const emptySwitchRoot = createEl('div', { id: 'otherSwitch', querySelectorAll: () => [] });
  queryAllMap.set('[data-fab-switch-root]', [emptySwitchRoot]);
  queryAllMap.set('form[data-auto-save-draft]', [multiForm]);
  layout.initLayoutModule();
  multiForm.dispatchEvent(makeEvent('input'));

  draftForm.dispatchEvent(makeEvent('input'));
  assert.ok(sessionMap.get('fab_draft_draftForm'));
  draftForm.dispatchEvent(makeEvent('submit'));
  assert.equal(sessionMap.has('fab_draft_draftForm'), false);
});

test('contextMenu.js covers show/hide, contextmenu, dblclick navigation and long press', () => {
  resetAll();
  const menu = createEl('div', { id: 'contextMenu' });
  const titleEl = createEl('div', { id: 'contextTitle' });
  const detailLink = createEl('a', { id: 'contextDetail' });
  const viewLink = createEl('a', { id: 'contextView' });
  const printLink = createEl('a', { id: 'contextPrint' });
  const editLink = createEl('a', { id: 'contextEdit' });
  const dividerEl = createEl('div', { id: 'contextDivider' });
  const deleteForm = createEl('form', { id: 'contextDeleteForm' });
  const deleteBtn = createEl('button', { id: 'contextDelete' });
  Object.entries({ contextMenu: menu, contextTitle: titleEl, contextDetail: detailLink, contextView: viewLink, contextPrint: printLink, contextEdit: editLink, contextDivider: dividerEl, contextDeleteForm: deleteForm, contextDelete: deleteBtn })
    .forEach(([k, v]) => elementsById.set(k, v));

  contextMenu.initContextMenuModule();

  const row = createEl('tr', {
    classes: ['context-target'],
    dataset: {
      label: 'Client Très Long Pour Tester Troncature',
      detailUrl: '/contacts/clients/1',
      printUrl: '/print/sale/1',
      editUrl: '/operations/sales/1/edit',
      deleteUrl: '/operations/sales/1/delete',
      deleteLabel: 'cette vente',
    },
  });
  const cell = createEl('td', { closest: s => s.includes('.context-target') || s === 'tr' ? row : null });
  const ctxEv = makeEvent('contextmenu', { target: cell, clientX: 50, clientY: 60 });
  document.dispatchEvent(ctxEv);
  assert.equal(ctxEv.defaultPrevented, true);
  assert.equal(menu.style.display, 'block');
  assert.equal(dividerEl.style.display, 'block');

  deleteBtn.onclick(makeEvent('click'));

  document.dispatchEvent(makeEvent('click', { target: createEl('div', { closest: () => null }) }));
  assert.equal(menu.style.display, 'none');

  const dblEv = makeEvent('dblclick', { target: cell });
  document.dispatchEvent(dblEv);
  assert.equal(globalThis.location.href, '/contacts/clients/1');

  document.dispatchEvent(makeEvent('touchstart', { target: cell, touches: [{ clientX: 40, clientY: 40 }] }));
  flushTimeouts();
  assert.equal(menu.style.display, 'block');
  document.dispatchEvent(makeEvent('touchend'));
  window.dispatchEvent(makeEvent('scroll'));
  assert.equal(menu.style.display, 'none');

  // Auto-detected detail/edit links, custom editAction and empty row hide
  globalThis.window._customEdit = rowEl => { globalThis._editedRow = rowEl; };
  const autoDetail = createEl('a', { href: '/contacts/clients/9', classes: ['contacts-link'] });
  const autoEdit = createEl('a', { href: '/contacts/clients/9/edit' });
  const autoCell = createEl('td', { classes: ['col-name'], textContent: 'Auto Name' });
  const autoRow = createEl('tr', {
    classes: ['context-target'],
    dataset: { editAction: '_customEdit' },
    querySelector: sel => sel.includes('contacts-link') ? autoDetail : sel.includes('edit') ? autoEdit : sel.includes('col-name') ? autoCell : null,
  });
  const autoTd = createEl('td', { closest: s => s.includes('.context-target') || s === 'tr' ? autoRow : null });
  document.dispatchEvent(makeEvent('contextmenu', { target: autoTd, clientX: 10, clientY: 10 }));
  editLink.onclick && editLink.onclick(makeEvent('click'));
  document.dispatchEvent(makeEvent('dblclick', { target: autoTd }));
  assert.equal(globalThis._editedRow, autoRow);

  // Header/colspan/empty row ignored & hides menu
  const emptyRow = createEl('tr', { classes: ['context-target'], querySelector: sel => sel.includes('colspan') ? createEl('td') : null });
  const emptyTd = createEl('td', { closest: s => s.includes('.context-target') || s === 'tr' ? emptyRow : null });
  document.dispatchEvent(makeEvent('contextmenu', { target: emptyTd, clientX: 5, clientY: 5 }));
  assert.equal(menu.style.display, 'none');

  // dblclick fallback: primaryLink & editUrl & actionLink
  const pRow = createEl('tr', { querySelector: sel => sel.includes('contacts-link') ? autoDetail : null });
  document.dispatchEvent(makeEvent('dblclick', { target: createEl('td', { closest: s => s === 'tr' ? pRow : null }) }));
  assert.equal(globalThis.location.href, '/contacts/clients/9');
  const eRow = createEl('tr', { dataset: { editUrl: '/items/5/edit' }, querySelector: () => null });
  document.dispatchEvent(makeEvent('dblclick', { target: createEl('td', { closest: s => s === 'tr' ? eRow : null }) }));
  assert.equal(globalThis.location.href, '/items/5/edit');
  const aRow = createEl('tr', { querySelector: sel => sel.includes('col-actions') ? autoEdit : null });
  document.dispatchEvent(makeEvent('dblclick', { target: createEl('td', { closest: s => s === 'tr' ? aRow : null }) }));
  assert.equal(globalThis.location.href, '/contacts/clients/9/edit');
  const noRow = createEl('tr', { classes: ['context-target'], querySelector: () => null });
  document.dispatchEvent(makeEvent('contextmenu', { target: createEl('td', { closest: s => s.includes('.context-target') || s === 'tr' ? noRow : null }), clientX: 5, clientY: 5 }));
  assert.equal(menu.style.display, 'none');
});

test('tables.js covers setupGrid, search filter, date/number/text sorting and keyboard sort', () => {
  resetAll();
  const thDate = createEl('th', { classes: ['col-date'], textContent: 'Date' });
  const thMoney = createEl('th', { classes: ['col-money'], textContent: 'Total' });
  const thText = createEl('th', { textContent: 'Nom' });
  const mkRow = (d, m, n, seq) => createEl('tr', {
    dataset: { sortSequence: String(seq) },
    textContent: `${d} ${m} ${n}`,
    cells: [
      createEl('td', { classes: ['col-date'], textContent: d }),
      createEl('td', { classes: ['col-money'], textContent: m }),
      createEl('td', { textContent: n }),
    ],
  });
  const r1 = mkRow('2026-12-20', '1 200,50 DA', 'Zara', 1);
  const r2 = mkRow('21/12/2026', '1,200.50 DA', 'Amine', 2);
  const r3 = mkRow('—', '—', '', 3);
  const r4 = mkRow('2026-12-20', '1.200.500', 'Bilel', 4);
  const tbody = createEl('tbody', { querySelectorAll: () => [r1, r2, r3, r4] });
  tbody.appendChild(r1); tbody.appendChild(r2); tbody.appendChild(r3); tbody.appendChild(r4);
  const card = createEl('div', { classes: ['card'], querySelectorAll: sel => sel === 'form' ? [createEl('form', { method: 'GET' })] : [] });
  const tableWrap = createEl('div', { classes: ['table-responsive'] });
  const parent = createEl('div');
  const table = createEl('table', {
    classes: ['js-datagrid'],
    tBodies: [tbody],
    querySelectorAll: sel => sel.includes('thead th') ? [thDate, thMoney, thText] : [],
  });
  parent.appendChild(card);
  card.appendChild(tableWrap);
  tableWrap.appendChild(table);
  document.body.classList.add('desktop-app');
  queryMap.set('.app-content', parent);
  queryAllMap.set('table.js-datagrid', [table]);
  globalThis.location.search = '?q=a';

  tables.initTablesModule();
  assert.equal(table.dataset.enhanced, '1');

  thDate.click();
  assert.equal(thDate.getAttribute('aria-sort'), 'descending');
  thDate.click();
  assert.equal(thDate.getAttribute('aria-sort'), 'ascending');
  thMoney.click();
  thMoney.click();
  thText.dispatchEvent(makeEvent('keydown', { key: 'Enter' }));
  assert.equal(thText.getAttribute('aria-sort'), 'ascending');

  // Direct table without existing .table-responsive wrapper (non-desktop scroll)
  document.body.classList.remove('desktop-app');
  const bareRow = mkRow('22/12/26', '25,00 DA', 'Nora', 1);
  const bareBody = createEl('tbody', { querySelectorAll: () => [bareRow] });
  bareBody.appendChild(bareRow);
  const bareWrap = createEl('div');
  const bareTable = createEl('table', {
    classes: ['js-datagrid'],
    tBodies: [bareBody],
    querySelectorAll: sel => sel.includes('thead th') ? [thDate, thMoney, thText] : [],
  });
  bareWrap.appendChild(bareTable);
  tables.initDataGrids(bareWrap);
  thDate.click();
  const searchInput = bareWrap.querySelector('input');
  if (searchInput) {
    searchInput.value = 'nora';
    searchInput.dispatchEvent(makeEvent('input'));
    assert.equal(bareRow.style.display, '');
    searchInput.value = 'zzz';
    searchInput.dispatchEvent(makeEvent('input'));
    assert.equal(bareRow.style.display, 'none');
    searchInput.value = '';
    searchInput.dispatchEvent(makeEvent('input'));
  }

  // Table with existing .table-responsive & no external GET filter (search bar injected)
  const exWrap = createEl('div', { classes: ['table-responsive'] });
  const exParent = createEl('div');
  const exBody = createEl('tbody', { querySelectorAll: () => [mkRow('2026-12-22', '10', 'Sam', 1)] });
  const exTable = createEl('table', { classes: ['js-datagrid'], tBodies: [exBody], querySelectorAll: () => [] });
  exParent.appendChild(exWrap);
  exWrap.appendChild(exTable);
  tables.initDataGrids(exParent);

  document.dispatchEvent(new CustomEvent('fab:panel-open', { detail: { panel: parent } }));
  globalThis.location.search = '?q=zara';
  window.dispatchEvent(makeEvent('popstate'));
});

test.after(() => {
  globalThis.setTimeout = realSetTimeout;
  globalThis.clearTimeout = realClearTimeout;
  globalThis.setInterval = realSetInterval;
});
