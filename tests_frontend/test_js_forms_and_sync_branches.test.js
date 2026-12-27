/**
 * Branch coverage tests for forms.js and offline-sync.js (G-COV-3).
 * Uses direct ES imports without ?t= cache busting to keep V8 reports deterministic.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const origWindow = globalThis.window;
const origDocument = globalThis.document;
const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
const origFetch = globalThis.fetch;
const origConfirm = globalThis.confirm;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;
const origSetInterval = globalThis.setInterval;
const origIndexedDB = globalThis.indexedDB;
const intervals = [];

const docListeners = new Map();
const winListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const queryAllMap = new Map();
const scheduledTimeouts = [];

function makeEvent(type, extra = {}) {
  let defaultPrevented = false;
  let stopped = false;
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    key: extra.key || '',
    shiftKey: Boolean(extra.shiftKey),
    altKey: Boolean(extra.altKey),
    ctrlKey: Boolean(extra.ctrlKey),
    metaKey: Boolean(extra.metaKey),
    get defaultPrevented() { return defaultPrevented; },
    get stopped() { return stopped; },
    preventDefault() { defaultPrevented = true; },
    stopPropagation() { stopped = true; },
    stopImmediatePropagation() { stopped = true; },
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
    name: opts.name || '',
    type: opts.type || '',
    method: opts.method || '',
    target: opts.target || '',
    value: opts.value ?? '',
    innerHTML: opts.innerHTML || '',
    textContent: opts.textContent || '',
    hidden: false,
    disabled: Boolean(opts.disabled),
    focused: false,
    clicked: false,
    dataset: { ...(opts.dataset || {}) },
    style: { display: '' },
    selectedOptions: opts.selectedOptions || [],
    children,
    classList: {
      add: (...ns) => ns.forEach(n => classes.add(n)),
      remove: (...ns) => ns.forEach(n => classes.delete(n)),
      contains: n => classes.has(n),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    hasAttribute: k => attrs.has(k),
    removeAttribute: k => attrs.delete(k),
    appendChild(child) { children.push(child); return child; },
    focus() { el.focused = true; },
    click() {
      el.clicked = true;
      for (const fn of [...(listeners.get('click') || [])]) fn(makeEvent('click', { target: el }));
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    matches: opts.matches || (sel => {
      if (sel.includes(`name="${el.name}"`) && el.name) return true;
      if (sel.includes(`#${el.id}`) && el.id) return true;
      return false;
    }),
    closest: opts.closest || (() => null),
    querySelector: opts.querySelector || (() => null),
    querySelectorAll: opts.querySelectorAll || (() => []),
  };
  return el;
}

const fakeDoc = {
  body: makeEl('body'),
  getElementById: id => elementsById.get(id) || null,
  querySelector: sel => queryMap.get(sel) || null,
  querySelectorAll: sel => queryAllMap.get(sel) || [],
  createElement: tag => makeEl(tag),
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
  document: fakeDoc,
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(winListeners.get(evt.type) || [])]) fn(evt);
  },
  location: { origin: 'http://127.0.0.1:8000' },
};
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  writable: true,
  value: { onLine: true },
});
globalThis.setTimeout = (fn) => { scheduledTimeouts.push(fn); return scheduledTimeouts.length; };
globalThis.clearTimeout = () => {};
globalThis.setInterval = (fn) => { intervals.push(fn); return intervals.length; };

// In-memory IndexedDB fake for offline-sync.js
const idbRows = new Map();
let failStore = false;
function _makeIdbReq(resolveVal) {
  const r = { result: resolveVal, error: new Error('idb fail'), onsuccess: null, onerror: null };
  queueMicrotask(() => {
    if (failStore && r.onerror) r.onerror({ target: r });
    else if (r.onsuccess) r.onsuccess({ target: r });
  });
  return r;
}
globalThis.indexedDB = {
  open() {
    const req = { result: null, onsuccess: null, onerror: null, onupgradeneeded: null };
    const db = {
      objectStoreNames: { contains: () => true },
      transaction() {
        const tx = {
          oncomplete: null,
          onerror: null,
          objectStore() {
            return {
              index: () => ({
                getAll(status) {
                  return _makeIdbReq([...idbRows.values()].filter(row => row.status === status));
                },
                count(status) {
                  return _makeIdbReq([...idbRows.values()].filter(row => row.status === status).length);
                },
              }),
              add(val) {
                const id = idbRows.size + 1;
                idbRows.set(id, { ...val, id });
                return _makeIdbReq(id);
              },
              get(id) {
                return _makeIdbReq(idbRows.get(id));
              },
              put(val) {
                idbRows.set(val.id, { ...val });
                return _makeIdbReq(val.id);
              },
              getAll() {
                return _makeIdbReq([...idbRows.values()]);
              },
              delete(id) {
                idbRows.delete(id);
                return _makeIdbReq(undefined);
              },
            };
          },
        };
        queueMicrotask(() => tx.oncomplete && tx.oncomplete());
        return tx;
      },
    };
    req.result = db;
    queueMicrotask(() => req.onsuccess && req.onsuccess({ target: req }));
    return req;
  },
};

test('forms.js covers rounding edge cases, credit badge states, confirm, submit guards, and keyboard shortcuts', async () => {
  const forms = await import('../static/js/modules/forms.js');

  // Decimal rounding edge cases (ROUND_HALF_EVEN)
  assert.equal(forms.toCentsHalfEven(''), 0);
  assert.equal(forms.toCentsHalfEven('abc'), 0);
  assert.equal(forms.toCentsHalfEven('0'), 0);
  assert.equal(forms.toCentsHalfEven('-1,5'), -150);
  assert.equal(forms.toCentsHalfEven('2.005'), 200); // even tie
  assert.equal(forms.toCentsHalfEven('2.015'), 202); // odd tie
  assert.equal(forms.toCentsHalfEven('2.006'), 201); // > half
  assert.equal(forms.toCentsHalfEven('2.004'), 200); // < half
  assert.equal(forms.lineTotalCents('bad', '5'), 0);
  assert.equal(forms.lineTotalCents('-2', '1.005'), -201);

  // initFormsModule: CSRF injection + date rules + pre-selected client badge
  const csrfMeta = makeEl('meta', { attrs: { content: 'tok-form' } });
  queryMap.set('meta[name="csrf-token"]', csrfMeta);
  const postNew = makeEl('form', { method: 'post', querySelector: () => null });
  const postHasCsrf = makeEl('form', { method: 'POST', querySelector: () => makeEl('input') });
  queryAllMap.set('form[method="post"],form[method="POST"]', [postNew, postHasCsrf]);

  const dSkip = makeEl('input', { dataset: { noAutoDate: '1' } });
  const dSet = makeEl('input', { value: '2026-01-01' });
  const dGet = makeEl('input', { closest: () => makeEl('form', { method: 'get' }) });
  const dPost = makeEl('input', { closest: () => makeEl('form', { method: 'post' }) });
  queryAllMap.set('input[type="date"]', [dSkip, dSet, dGet, dPost]);

  const badge = makeEl('div', { classes: ['client-credit-badge'] });
  const totalEl = makeEl('span', { id: 'saleDocumentTotal', dataset: { originalClient: '1', originalDebt: '10', totalCents: 'bad' }, textContent: '50,00 DA' });
  const saleType = makeEl('select', { name: 'sale_type', value: 'credit' });
  const clientSelect = makeEl('select', {
    name: 'client_id',
    value: '1',
    selectedOptions: [{ value: '1', dataset: { creditLimit: '100', balance: '20' } }],
    closest: () => formScope,
  });
  const formScope = makeEl('form', {
    method: 'post',
    querySelector: sel => {
      if (sel.includes('client-credit-badge')) return badge;
      if (sel === '#saleDocumentTotal') return totalEl;
      if (sel.includes('sale_type')) return saleType;
      if (sel.includes('client_id')) return clientSelect;
      return null;
    },
  });
  queryAllMap.set('select[name="client_id"]', [clientSelect]);
  queryAllMap.set('button.is-loading, input.is-loading', []);
  queryAllMap.set('form[data-submitting="true"]', []);

  forms.initFormsModule();
  assert.equal(postNew.children.length, 1);
  assert.equal(dSkip.value, '');
  assert.equal(dSet.value, '2026-01-01');
  assert.equal(dGet.value, '');
  assert.ok(dPost.value.length === 10);

  // Credit badge branches: null, no badge, empty option, info, warning >=80%, overlimit, unlimited >0, <0, ===0
  forms.updateClientCreditStatus(null);
  clientSelect.selectedOptions = [{ value: '' }];
  forms.updateClientCreditStatus(clientSelect);
  assert.equal(badge.style.display, 'none');

  totalEl.dataset.totalCents = '8000'; // 80 DA
  clientSelect.selectedOptions = [{ value: '1', dataset: { creditLimit: '100', balance: '20' } }]; // 20 - 10 + 80 = 90 >= 80%
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-warning'));

  totalEl.dataset.totalCents = '9500'; // 95 DA -> 105 > 100 overlimit
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-danger'));

  saleType.value = 'cash'; // not credit -> info
  totalEl.dataset.totalCents = '1000';
  clientSelect.selectedOptions = [{ value: '2', dataset: { creditLimit: '100', balance: '10' } }];
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-info'));

  // Unlimited limit branches
  clientSelect.selectedOptions = [{ value: '2', dataset: { creditLimit: '0', balance: '25' } }];
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-warning'));
  clientSelect.selectedOptions = [{ value: '2', dataset: { creditLimit: '0', balance: '-15' } }];
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-success'));
  clientSelect.selectedOptions = [{ value: '2', dataset: { creditLimit: '0', balance: '0' } }];
  forms.updateClientCreditStatus(clientSelect);
  assert.ok(badge.className.includes('alert-secondary'));

  // Missing dataset.totalCents falls back to textContent
  delete totalEl.dataset.totalCents;
  saleType.value = 'dette';
  clientSelect.selectedOptions = [{ value: '2', dataset: { creditLimit: '100', balance: '10' } }];
  forms.updateClientCreditStatus(clientSelect);
  assert.equal(badge.style.display, 'block');

  // fab:sale-total & change listeners
  fakeDoc.dispatchEvent(makeEvent('fab:sale-total', { target: clientSelect }));
  fakeDoc.dispatchEvent(makeEvent('change', { target: clientSelect }));
  fakeDoc.dispatchEvent(makeEvent('change', { target: null }));

  // data-confirm cancel & proceed
  const confirmEl = makeEl('button', { attrs: { 'data-confirm': 'Supprimer ?' } });
  confirmEl.closest = sel => (sel === '[data-confirm]' ? confirmEl : null);
  globalThis.confirm = () => false;
  const cancelEvt = makeEvent('click', { target: confirmEl });
  fakeDoc.dispatchEvent(cancelEvt);
  assert.equal(cancelEvt.defaultPrevented, true);

  globalThis.confirm = () => true;
  const okEvt = makeEvent('click', { target: confirmEl });
  fakeDoc.dispatchEvent(okEvt);
  assert.equal(okEvt.defaultPrevented, false);

  // submit guards + spinner + 8s fallback reset
  const getForm = makeEl('form', { method: 'get' });
  fakeDoc.dispatchEvent(makeEvent('submit', { target: getForm }));
  const noSpinForm = makeEl('form', { method: 'post', dataset: { noSpinner: '1' } });
  fakeDoc.dispatchEvent(makeEvent('submit', { target: noSpinForm }));
  const blankForm = makeEl('form', { method: 'post', target: '_blank' });
  fakeDoc.dispatchEvent(makeEvent('submit', { target: blankForm }));
  const busyForm = makeEl('form', { method: 'post', dataset: { submitting: 'true' } });
  const busyEvt = makeEvent('submit', { target: busyForm });
  fakeDoc.dispatchEvent(busyEvt);
  assert.equal(busyEvt.defaultPrevented, true);

  const subBtn = makeEl('button', { type: 'submit', innerHTML: 'Valider' });
  const realForm = makeEl('form', { method: 'post', querySelector: () => subBtn });
  scheduledTimeouts.length = 0;
  fakeDoc.dispatchEvent(makeEvent('submit', { target: realForm }));
  assert.equal(subBtn.classList.contains('is-loading'), true);
  scheduledTimeouts.forEach(fn => fn());
  assert.equal(subBtn.classList.contains('is-loading'), false);
  assert.equal(realForm.dataset.submitting, 'false');

  // Counter keyboard shortcuts (Enter on item -> qty -> price -> addLine)
  const qtyEl = makeEl('input', { classes: ['sale-qty'] });
  const priceEl = makeEl('input', { classes: ['sale-price'] });
  const itemEl = makeEl('select', { classes: ['sale-item'] });
  const nextSel = makeEl('select');
  const rowEl = makeEl('div', {
    classes: ['doc-line-card'],
    querySelector: sel => (sel.includes('qty') ? qtyEl : sel.includes('price') ? priceEl : nextSel),
  });
  itemEl.closest = sel => (sel === '.doc-line-card' ? rowEl : null);
  qtyEl.closest = sel => (sel === '.doc-line-card' ? rowEl : null);
  const addSaleLine = makeEl('button', { id: 'addSaleLine' });
  const saleLines = makeEl('div', { id: 'saleLines', querySelectorAll: () => [rowEl] });
  elementsById.set('addSaleLine', addSaleLine);
  elementsById.set('saleLines', saleLines);

  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: itemEl }));
  assert.equal(qtyEl.focused, true);
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: qtyEl }));
  assert.equal(priceEl.focused, true);
  scheduledTimeouts.length = 0;
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Enter', target: priceEl }));
  assert.equal(addSaleLine.clicked, true);
  scheduledTimeouts.forEach(fn => fn());
  assert.equal(nextSel.focused, true);
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Enter', shiftKey: true, target: itemEl }));
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Tab', target: itemEl }));

  // resetSubmittingButtons with custom root
  const loadBtn = makeEl('button', { classes: ['is-loading', 'disabled'], disabled: true, attrs: { 'data-original-html': '<span>OK</span>' } });
  const stuckForm = makeEl('form', { dataset: { submitting: 'true' } });
  const root = makeEl('div', {
    querySelectorAll: sel => (sel.includes('is-loading') ? [loadBtn] : [stuckForm]),
  });
  forms.resetSubmittingButtons(root);
  assert.equal(loadBtn.disabled, false);
  assert.equal(loadBtn.innerHTML, '<span>OK</span>');
  assert.equal(stuckForm.dataset.submitting, 'false');

  // Trigger pageshow listener
  globalThis.window.dispatchEvent(makeEvent('pageshow'));
  elementsById.clear();
  queryMap.clear();
  queryAllMap.clear();
});

test('offline-sync.js covers pending/conflict pill states, single & bulk sync receipts, retries, and errors', async () => {
  const { updateNetworkPillUI, syncPendingOperations, syncOperationsBulk } = await import('../static/js/offline-sync.js');

  const pill = makeEl('div', { id: 'navNetworkStatus' });
  const dot = makeEl('span', { id: 'networkPillDot' });
  const icon = makeEl('i', { id: 'networkPillIcon' });
  const label = makeEl('span', { id: 'networkPillLabel' });
  const badge = makeEl('span', { id: 'offline-pending-badge' });
  elementsById.set('navNetworkStatus', pill);
  elementsById.set('networkPillDot', dot);
  elementsById.set('networkPillIcon', icon);
  elementsById.set('networkPillLabel', label);
  queryAllMap.set('#offline-pending-badge, .offline-pending-badge, #mobile-offline-pending-badge', [badge]);
  queryMap.set('meta[name="csrf-token"]', makeEl('meta', { attrs: { content: 'csrf-sync' } }));

  // Seed conflict & pending rows -> pill shows conflict
  idbRows.clear();
  idbRows.set(1, { id: 1, status: 'pending', mutation_id: 'm1', type: 'sale', payload: {}, retry_count: 0 });
  idbRows.set(2, { id: 2, status: 'conflict', mutation_id: 'm2', type: 'sale', payload: {}, retry_count: 0 });
  globalThis.navigator.onLine = false;
  await updateNetworkPillUI();
  assert.ok(label.textContent.includes('2 (Hors-ligne)'));
  globalThis.navigator.onLine = true;
  await updateNetworkPillUI();
  assert.ok(pill.classList.contains('is-conflict'));

  // Remove conflict -> pending pill
  idbRows.delete(2);
  await updateNetworkPillUI();
  assert.ok(pill.classList.contains('is-pending'));

  // syncPendingOperations: 202 staged throws -> retry, 409 JSON -> conflict, 500 non-JSON with retry_count=2 -> failed
  idbRows.clear();
  idbRows.set(10, { id: 10, status: 'pending', mutation_id: 'm10', type: 'sale', payload: {}, retry_count: 0 });
  idbRows.set(11, { id: 11, status: 'pending', mutation_id: 'm11', type: 'sale', payload: {}, retry_count: 0 });
  idbRows.set(12, { id: 12, status: 'pending', mutation_id: 'm12', type: 'sale', payload: {}, retry_count: 2 });
  idbRows.set(13, { id: 13, status: 'pending', mutation_id: 'm13', type: 'sale', payload: {}, retry_count: 0 });
  let call = 0;
  globalThis.fetch = async () => {
    call++;
    if (call === 1) return { ok: true, status: 202, json: async () => ({ ok: true, mutation_id: 'm10' }) };
    if (call === 2) return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'stock bas' }) };
    if (call === 3) return { ok: false, status: 500, text: async () => 'boom' };
    return { ok: true, status: 200, json: async () => ({ ok: true, mutation_id: 'm13' }) };
  };
  const resSingle = await syncPendingOperations();
  assert.equal(resSingle.synced, 1);
  assert.equal(resSingle.conflicts, 1);
  assert.equal(resSingle.failed, 2);

  // syncOperationsBulk: mixed receipts + duplicate mutation_id ignored
  const bulkOps = [
    { id: 20, mutation_id: 'b20', type: 'sale', payload: {}, retry_count: 0 },
    { id: 21, mutation_id: 'b21', type: 'sale', payload: {}, retry_count: 0 },
    { id: 22, mutation_id: 'b22', type: 'sale', payload: {}, retry_count: 2 },
    { id: 23, mutation_id: 'b23', type: 'sale', payload: {}, retry_count: 0 },
    { id: 24, mutation_id: 'b24', type: 'sale', payload: {}, retry_count: 0 },
    { id: 25, mutation_id: 'b25', type: 'sale', payload: {}, retry_count: 0 },
  ];
  bulkOps.forEach(op => idbRows.set(op.id, { ...op, status: 'pending' }));
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      results: [
        { mutation_id: 'b20', status: 'staged', status_code: 202 },
        { mutation_id: 'b21', status: 'conflict', status_code: 409, error: 'dup' },
        { mutation_id: 'b22', status: 'error', status_code: 503, error: 'down' },
        { mutation_id: 'b23', status: 'synced', status_code: 200 },
        { mutation_id: 'b24', status: 'weird', status_code: 418 },
        { mutation_id: 'b25', status: 'synced', status_code: 200 },
        { mutation_id: 'b25', status: 'synced', status_code: 200 }, // duplicate ignored
      ],
    }),
  });
  await syncOperationsBulk(bulkOps);
  assert.equal(idbRows.get(21).status, 'conflict');
  assert.equal(idbRows.get(22).status, 'failed');
  assert.equal(idbRows.get(23).status, 'synced');
  assert.equal(idbRows.get(24).status, 'conflict');

  // syncOperationsBulk HTTP 500 error throws & marks pending/failed
  globalThis.fetch = async () => ({ ok: false, status: 500, text: async () => JSON.stringify({ detail: 'server err' }) });
  await assert.rejects(() => syncOperationsBulk([bulkOps[0]]));

  // syncOperationsBulk HTTP 409 error throws & marks conflict
  globalThis.fetch = async () => ({ ok: false, status: 409, text: async () => 'plain conflict' });
  await assert.rejects(() => syncOperationsBulk([bulkOps[0]]));
  assert.equal(idbRows.get(20).status, 'conflict');

  idbRows.clear();
  elementsById.clear();
  queryMap.clear();
  queryAllMap.clear();
});

test('offline-sync.js covers cacheReferenceData Bearer pagination/errors and initOfflineSync events', async () => {
  const { cacheReferenceData, initOfflineSync } = await import('../static/js/offline-sync.js');
  const { generateUUID } = await import('../static/js/offline-db.js');

  // generateUUID fallback when crypto.randomUUID is absent
  const origCryptoDesc = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value: undefined });
  assert.match(generateUUID(), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  if (origCryptoDesc) Object.defineProperty(globalThis, 'crypto', origCryptoDesc);

  // cacheReferenceData: offline, auth-page, no-bearer
  globalThis.navigator.onLine = false;
  assert.equal((await cacheReferenceData({ authorization: 'Bearer x' })).reason, 'offline');
  globalThis.navigator.onLine = true;
  fakeDoc.body.classList.add('auth-page');
  assert.equal((await cacheReferenceData({ authorization: 'Bearer x' })).reason, 'auth-page');
  fakeDoc.body.classList.remove('auth-page');
  assert.equal((await cacheReferenceData({})).reason, 'no-bearer-token');

  // cacheReferenceData: multi-page Bearer success + 401 abort + network throw
  let pageCount = 0;
  globalThis.fetch = async (url) => {
    if (url.includes('/api/v1/clients') && url.includes('page=1')) {
      pageCount++;
      return { ok: true, status: 200, json: async () => ({ data: [{ id: 1 }], meta: { returned: 100, total: 101 } }) };
    }
    return { ok: true, status: 200, json: async () => ({ data: [{ id: 2 }], meta: { returned: 1, total: 101 } }) };
  };
  await cacheReferenceData({ authorization: 'Bearer tok' });
  assert.equal(pageCount, 1);

  globalThis.fetch = async () => ({ ok: false, status: 401 });
  await cacheReferenceData({ authorization: 'Bearer tok' });

  globalThis.fetch = async () => ({ ok: false, status: 500 });
  await cacheReferenceData({ authorization: 'Bearer tok' });

  globalThis.fetch = async () => { throw new Error('offline net'); };
  await cacheReferenceData({ authorization: 'Bearer tok' });

  // initOfflineSync pill click (offline + vibrate, then online synced) + window events + interval
  const pill = makeEl('div', { id: 'navNetworkStatus' });
  const dot = makeEl('span', { id: 'networkPillDot' });
  const icon = makeEl('i', { id: 'networkPillIcon' });
  const label = makeEl('span', { id: 'networkPillLabel' });
  elementsById.set('navNetworkStatus', pill);
  elementsById.set('networkPillDot', dot);
  elementsById.set('networkPillIcon', icon);
  elementsById.set('networkPillLabel', label);
  idbRows.clear();
  intervals.length = 0;
  globalThis.navigator.vibrate = () => true;
  initOfflineSync();

  globalThis.navigator.onLine = false;
  pill.click();
  globalThis.navigator.onLine = true;
  pill.click();
  await new Promise(r => origSetTimeout(r, 15));

  globalThis.window.dispatchEvent(makeEvent('online'));
  globalThis.window.dispatchEvent(makeEvent('offline'));
  globalThis.navigator.onLine = true;
  for (const fn of intervals) await fn();

  elementsById.clear();
  delete globalThis.navigator.vibrate;
});

test('offline-db.js covers onerror rejection paths and missing-id no-op updates', async () => {
  const dbMod = await import('../static/js/offline-db.js');
  // Missing IDs resolve cleanly without throwing
  await dbMod.updateOperationStatus(99999, 'synced');
  assert.equal(await dbMod.resolveConflict(99999, {}), false);
  assert.equal(await dbMod.getRefData('missing_key_xyz'), null);

  // Trigger genuine onerror rejections across all IndexedDB wrappers
  failStore = true;
  await assert.rejects(() => dbMod.queueOperation('sale', { a: 1 }));
  await assert.rejects(() => dbMod.getOperationsByStatus('pending'));
  await assert.rejects(() => dbMod.updateOperationStatus(1, 'failed'));
  await assert.rejects(() => dbMod.resolveConflict(1, { b: 2 }));
  await assert.rejects(() => dbMod.deleteOperation(1));
  await assert.rejects(() => dbMod.cacheRefData('clients', []));
  await assert.rejects(() => dbMod.getRefData('clients'));
  failStore = false;
});

test.after(() => {
  globalThis.window = origWindow;
  globalThis.document = origDocument;
  if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
  else delete globalThis.navigator;
  globalThis.fetch = origFetch;
  globalThis.confirm = origConfirm;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
  globalThis.setInterval = origSetInterval;
  globalThis.indexedDB = origIndexedDB;
});
