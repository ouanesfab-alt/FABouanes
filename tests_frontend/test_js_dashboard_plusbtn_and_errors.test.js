/**
 * Fresh-process branch coverage test for dashboard.js IIFE alternate DOM paths (G-COV-3).
 * No ?t= cache busting; runs in its own Node test worker so V8 merges coverage cleanly.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const origWindow = globalThis.window;
const origDocument = globalThis.document;
const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
const origFetch = globalThis.fetch;
const origLocalStorage = globalThis.localStorage;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;
const origSetInterval = globalThis.setInterval;
const origClearInterval = globalThis.clearInterval;
const origMediaRecorder = globalThis.MediaRecorder;
const origFileReader = globalThis.FileReader;

const docListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const localMap = new Map();

function makeEvent(type, extra = {}) {
  return {
    type,
    bubbles: true,
    cancelable: true,
    target: extra.target || null,
    key: extra.key || '',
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
    value: opts.value ?? '',
    placeholder: '',
    get title() { return attrs.get('title') || ''; },
    set title(v) { attrs.set('title', String(v)); },
    textContent: '',
    innerHTML: opts.innerHTML || '',
    disabled: false,
    scrollHeight: 40,
    scrollTop: 0,
    style: { display: '', height: '', opacity: '', cssText: '' },
    dataset: { ...(opts.dataset || {}) },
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
    appendChild(c) { children.push(c); return c; },
    remove() {},
    contains: () => false,
    focus() {},
    scrollTo(opts) { el.lastScrollTo = opts; },
    click() {
      for (const fn of [...(listeners.get('click') || [])]) fn(makeEvent('click', { target: el }));
    },
    setSelectionRange() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of [...(listeners.get(evt.type) || [])]) fn(evt);
    },
    closest: opts.closest || (() => null),
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  return el;
}

const docEl = makeEl('html', { attrs: { 'data-theme': 'light' } });
const fakeDoc = {
  documentElement: docEl,
  body: makeEl('body'),
  activeElement: null,
  getElementById: id => elementsById.get(id) || null,
  querySelector: sel => queryMap.get(sel) || null,
  querySelectorAll: () => [],
  createElement: tag => makeEl(tag),
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  dispatchEvent(evt) {
    for (const fn of [...(docListeners.get(evt.type) || [])]) fn(evt);
  },
};

const hero = makeEl('div', { id: 'fabHero' });
const chatArea = makeEl('div', { id: 'fabChatArea' });
const input = makeEl('textarea', { id: 'fabChatInput' });
const sendBtn = makeEl('button', { id: 'fabSendBtn' });
// Intentionally omit fabStopBtn to exercise plusBtn recording fallback!
const plusBtn = makeEl('button', { id: 'fabPlusBtn', innerHTML: '<i class="bi bi-plus"></i>', attrs: { title: 'Plus', 'data-bs-toggle': 'dropdown' } });
const micBtn = makeEl('button', { id: 'fabMicBtn' });
const soundwave = makeEl('div', { id: 'fabSoundwave' });
const clearBtnMobile = makeEl('button', { id: 'fabClearChatBtnMobile' });
const kpiOverlay = makeEl('div', { id: 'kpiSheetOverlay', classes: ['open'] });
const fileChip = makeEl('div', { id: 'fabFileChip' });

Object.entries({
  fabHero: hero,
  fabChatArea: chatArea,
  fabChatInput: input,
  fabSendBtn: sendBtn,
  fabPlusBtn: plusBtn,
  fabMicBtn: micBtn,
  fabSoundwave: soundwave,
  fabClearChatBtnMobile: clearBtnMobile,
  kpiSheetOverlay: kpiOverlay,
  fabFileChip: fileChip,
}).forEach(([k, v]) => elementsById.set(k, v));

const csrfMeta = makeEl('meta', { attrs: { content: 'csrf-alt' } });
queryMap.set('meta[name="csrf-token"]', csrfMeta);

// Pre-seed thread with generic title and content string > 24 chars
localMap.set('fab_chat_expanded', 'false');
localMap.set('fab_assistant_active_thread_id', 'alt_1');
localMap.set('fab_assistant_threads', JSON.stringify([
  { id: 'alt_1', title: 'Nouvelle discussion 💬', history: [{ role: 'user', content: 'Un long message utilisateur pour tronquer le titre proprement' }] },
]));

globalThis.document = fakeDoc;
globalThis.window = {
  document: fakeDoc,
  location: { href: 'http://127.0.0.1:8000/' },
  addEventListener() {},
  speechSynthesis: { cancel() {} },
};
globalThis.localStorage = {
  getItem: k => (localMap.has(k) ? localMap.get(k) : null),
  setItem: (k, v) => localMap.set(k, String(v)),
  removeItem: k => localMap.delete(k),
};
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.clearTimeout = () => {};
let capturedInterval = null;
globalThis.setInterval = fn => { capturedInterval = fn; return 1; };
globalThis.clearInterval = () => {};

Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  writable: true,
  value: {
    mediaDevices: {
      getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
    },
  },
});

globalThis.MediaRecorder = class FakeMR {
  constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  static isTypeSupported() { return false; }
  start() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    if (this.ondataavailable) this.ondataavailable({ data: { size: 5 } });
    if (this.onstop) this.onstop();
  }
};
globalThis.window.MediaRecorder = globalThis.MediaRecorder;
globalThis.FileReader = class ErrFR {
  readAsDataURL() {
    this.result = null;
    if (this.onerror) this.onerror(new Error('audio read err'));
    // Real browsers also fire onloadend after onerror; must never trigger sendMessage([AUDIO:null|])
    if (this.onloadend) this.onloadend({ target: this });
  }
};

const chatFetchCalls = [];
globalThis.fetch = async (url) => {
  if (String(url).includes('/assistant/chat')) {
    chatFetchCalls.push(String(url));
  }
  if (String(url).includes('/api/assistant/threads')) {
    return { ok: true, json: async () => ({ threads: [] }) };
  }
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        let sent = false;
        return {
          async read() {
            if (sent) return { done: true };
            sent = true;
            return {
              done: false,
              value: new TextEncoder().encode('data: {"type":"final_response","text":"Salut [THEME:dark] [REDIRECT:/dashboard]"}\n\n'),
            };
          },
        };
      },
    },
  };
};

test('dashboard.js exercises plusBtn recording fallback, FileReader error, focus restore, and theme fallback', async () => {
  await import('../static/js/modules/dashboard.js');
  await new Promise(r => origSetTimeout(r, 15));

  // Focus restores chat view when history exists and scrolls chat area to bottom
  input.dispatchEvent(makeEvent('focus'));
  assert.equal(hero.classList.contains('chat-active'), true);
  assert.deepEqual(chatArea.lastScrollTo, { top: 40, behavior: 'auto' });

  // Escape closes KPI overlay without window.closeKpiSheet
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
  assert.equal(kpiOverlay.classList.contains('open'), false);

  // '/' shortcut focuses input when not inside input
  fakeDoc.activeElement = makeEl('div');
  fakeDoc.dispatchEvent(makeEvent('keydown', { key: '/' }));

  // Start recording -> plusBtn takes over -> stop via plusBtn -> triggers FileReader.onerror
  micBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => origSetTimeout(r, 15));
  assert.equal(plusBtn.title, "Arrêter l'enregistrement");
  assert.equal(input.disabled, true);
  if (capturedInterval) capturedInterval();
  plusBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => origSetTimeout(r, 15));
  assert.equal(plusBtn.title, 'Plus');
  assert.equal(plusBtn.getAttribute('data-bs-toggle'), 'dropdown');
  assert.equal(plusBtn.innerHTML, '<i class="bi bi-plus"></i>');
  assert.ok(micBtn.innerHTML.includes('bi-mic'));
  assert.equal(input.disabled, false);

  // Calling sendMessage without fabStopBtn is avoided; verify FileReader.onerror + onloadend sent zero /assistant/chat requests
  assert.equal(chatFetchCalls.length, 0);
  assert.ok(localMap.get('fab_assistant_threads').includes('Un long message'));

  // Mobile clear button clears chat & collapses
  clearBtnMobile.dispatchEvent(makeEvent('click'));
  assert.equal(chatArea.innerHTML, '');
});

test.after(() => {
  globalThis.window = origWindow;
  globalThis.document = origDocument;
  if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
  else delete globalThis.navigator;
  globalThis.fetch = origFetch;
  globalThis.localStorage = origLocalStorage;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
  globalThis.setInterval = origSetInterval;
  globalThis.clearInterval = origClearInterval;
  globalThis.MediaRecorder = origMediaRecorder;
  globalThis.FileReader = origFileReader;
});
