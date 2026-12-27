/**
 * Real-import coverage tests for dashboard.js and main.js (Node 20/24 compatible).
 * Completes genuine V8 coverage across all 17 first-party JS modules.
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
    cssText: '', display: '', height: '', position: '', opacity: '',
    transform: '', transition: '', width: '', left: '', top: '',
    marginTop: '', zIndex: '', borderRadius: '', backgroundColor: '',
    color: '', borderLeft: '', minWidth: '', maxWidth: '', boxShadow: '',
    cursor: '', pointerEvents: '', overflow: '',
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
    src: '',
    placeholder: '',
    title: '',
    textContent: opts.textContent || '',
    _innerHTML: '',
    get innerHTML() { return el._innerHTML; },
    set innerHTML(v) { el._innerHTML = String(v ?? ''); },
    hidden: Boolean(opts.hidden),
    disabled: Boolean(opts.disabled),
    paused: true,
    volume: 1,
    muted: false,
    currentTime: 5,
    duration: 20,
    scrollHeight: 64,
    isConnected: true,
    parentNode: null,
    parentElement: null,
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
      child.parentNode = el;
      child.parentElement = el;
      children.push(child);
      return child;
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
      if (event && !event.target) event.target = el;
      const list = [...(listeners.get(event.type) || [])];
      for (const fn of list) fn.call(el, event);
      return !event.defaultPrevented;
    },
    matches(sel) {
      return sel.split(',').some(part => {
        const s = part.trim();
        if (!s) return false;
        if (s.startsWith('#')) return el.id === s.slice(1);
        if (s.startsWith('.')) return el.classList.contains(s.slice(1));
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
      if (sel === '.bubble-content') {
        const bc = createEl('div', { classes: ['bubble-content'] });
        el.appendChild(bc);
        return bc;
      }
      if (sel === '.fab-status-text') {
        const st = createEl('span', { classes: ['fab-status-text'] });
        el.appendChild(st);
        return st;
      }
      if (sel === '.btn-confirm-write' || sel === '.btn-cancel-write') {
        const key = '__btn_' + sel;
        if (!el[key]) {
          el[key] = createEl('button', { classes: [sel.slice(1)] });
          el.appendChild(el[key]);
        }
        return el[key];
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
    play() { el.paused = false; return Promise.resolve(); },
    pause() { el.paused = true; },
    scrollTo() {},
    scrollIntoView() {},
    focus() { el._focused = true; },
    select() {},
    setSelectionRange() {},
    click() { el.dispatchEvent(makeEvent('click', { target: el })); },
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

const docListeners = new Map();
const winListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const queryAllMap = new Map();
const localMap = new Map();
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
  reload() {},
  replace(u) { this.href = u; },
};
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
  execCommand: () => true,
};
globalThis.indexedDB = {
  open() {
    const db = {
      objectStoreNames: { contains: () => true },
      createObjectStore: () => ({ indexNames: { contains: () => true }, createIndex() {} }),
      transaction: () => ({
        objectStore: () => ({
          index: () => ({ getAll: () => { const r = { result: [], onsuccess: null }; queueMicrotask(() => r.onsuccess && r.onsuccess({ target: r })); return r; } }),
          get: () => { const r = { result: undefined, onsuccess: null }; queueMicrotask(() => r.onsuccess && r.onsuccess({ target: r })); return r; },
          put: () => { const r = { result: 1, onsuccess: null }; queueMicrotask(() => r.onsuccess && r.onsuccess({ target: r })); return r; },
        }),
      }),
    };
    const req = { result: db, onsuccess: null, onerror: null, onupgradeneeded: null };
    queueMicrotask(() => req.onsuccess && req.onsuccess({ target: req }));
    return req;
  },
};
globalThis.localStorage = {
  getItem: k => localMap.has(k) ? localMap.get(k) : null,
  setItem: (k, v) => localMap.set(k, String(v)),
  removeItem: k => localMap.delete(k),
};
globalThis.requestAnimationFrame = cb => cb();
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.Event = class Event { constructor(type, init = {}) { this.type = type; this.bubbles = Boolean(init.bubbles); } };
globalThis.speechSynthesis = {
  speaking: false,
  cancel() { this.speaking = false; },
  speak(u) { this.speaking = true; if (u.onend) u.onend(); this.speaking = false; },
};
globalThis.SpeechSynthesisUtterance = class SpeechSynthesisUtterance { constructor(t) { this.text = t; } };
globalThis.FileReader = class FakeFileReader {
  readAsDataURL() {
    this.result = 'data:image/png;base64,iVBORw0KGgo=';
    if (this.onload) this.onload({ target: this });
    if (this.onloadend) this.onloadend({ target: this });
  }
};
globalThis.URL.createObjectURL = () => 'blob:fake-audio-url';
globalThis.MediaRecorder = class FakeMediaRecorder {
  constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  static isTypeSupported() { return true; }
  start() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    if (this.ondataavailable) this.ondataavailable({ data: { size: 10 } });
    if (this.onstop) this.onstop();
  }
};
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: {
    onLine: true,
    userAgent: 'Mozilla/5.0 (Windows NT 10.0)',
    clipboard: { writeText: async () => {} },
    mediaDevices: {
      getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
    },
  },
});

const hero = createEl('div', { id: 'fabHero' });
const chatArea = createEl('div', { id: 'fabChatArea' });
const input = createEl('textarea', { id: 'fabChatInput' });
const sendBtn = createEl('button', { id: 'fabSendBtn' });
const stopBtn = createEl('button', { id: 'fabStopBtn' });
const clearBtn = createEl('button', { id: 'fabClearChatBtn' });
const micBtn = createEl('button', { id: 'fabMicBtn' });
const soundwave = createEl('div', { id: 'fabSoundwave' });
const attachBtn = createEl('button', { id: 'fabAttachBtn' });
const fileInput = createEl('input', { id: 'fabFileInput', type: 'file' });
const fileChip = createEl('div', { id: 'fabFileChip' });
const fileName = createEl('span', { id: 'fabFileName' });
const fileIcon = createEl('span', { id: 'fabFileIcon' });
const removeFile = createEl('button', { id: 'fabRemoveFile' });
const kpiOverlay = createEl('div', { id: 'kpiSheetOverlay', classes: ['open'] });
const settingsOverlay = createEl('div', { id: 'fabSettingsOverlay', classes: ['show'] });
const themeToggleBtn = createEl('button', { id: 'themeToggleBtnNavbar' });

Object.entries({
  fabHero: hero, fabChatArea: chatArea, fabChatInput: input, fabSendBtn: sendBtn,
  fabStopBtn: stopBtn, fabClearChatBtn: clearBtn, fabMicBtn: micBtn, fabSoundwave: soundwave,
  fabAttachBtn: attachBtn, fabFileInput: fileInput, fabFileChip: fileChip, fabFileName: fileName,
  fabFileIcon: fileIcon, fabRemoveFile: removeFile, kpiSheetOverlay: kpiOverlay,
  fabSettingsOverlay: settingsOverlay, themeToggleBtnNavbar: themeToggleBtn,
}).forEach(([k, v]) => elementsById.set(k, v));

const searchBar = createEl('div', { classes: ['fab-search-bar'] });
queryMap.set('.fab-search-bar', searchBar);
const csrfMeta = createEl('meta');
csrfMeta.setAttribute('content', 'csrf-dash');
queryMap.set('meta[name="csrf-token"]', csrfMeta);

localMap.set('fab_chat_expanded', 'true');
localMap.set('fab_assistant_active_thread_id', 't1');
localMap.set('fab_assistant_threads', JSON.stringify([{
  id: 't1',
  title: 'Nouvelle discussion 💬',
  history: [
    { role: 'user', parts: [{ text: 'Analyse **ventes** *2026* [Lien](https://example.com) [Bad](javascript:alert(1))\n| Col | Val |\n| :--- | ---: |\n| A | 10 |\n```sql\nSELECT 1;\n```\n```json\n{"ok":true}\n```' }] },
    { role: 'model', parts: [{ text: '[AUDIO:data:audio/webm;base64,AAAA|Bonjour vocal]' }] },
  ],
}]));

function makeSseResponse(events) {
  const payload = events.map(ev => `data: ${JSON.stringify(ev)}\n\n`).join('');
  const bytes = new TextEncoder().encode(payload);
  let sent = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        return {
          async read() {
            if (sent) return { done: true, value: undefined };
            sent = true;
            return { done: false, value: bytes };
          },
        };
      },
    },
  };
}

let sseQueue = [];
globalThis.fetch = async (url) => {
  if (String(url).includes('/api/assistant/threads/save')) return { ok: true, status: 200, json: async () => ({ ok: true }) };
  if (String(url).includes('/api/assistant/threads')) {
    return { ok: true, status: 200, json: async () => ({ threads: JSON.parse(localMap.get('fab_assistant_threads')) }) };
  }
  if (String(url).includes('/assistant/chat')) return makeSseResponse(sseQueue.shift() || []);
  return { ok: true, status: 200, json: async () => ({ ok: true }) };
};

const dashboard = await import('../static/js/modules/dashboard.js');

test('dashboard.js destroys charts and handles Escape, voice note playback and history render', async () => {
  globalThis.window.kpiChartInstance = { destroy() { this.d = true; } };
  globalThis.window.reportChartInstances = { a: { destroy() {} } };
  globalThis.window.Chart = { instances: { b: { destroy() {} } } };
  dashboard.destroyDashboardCharts();
  assert.equal(globalThis.window.kpiChartInstance, null);
  document.dispatchEvent(new CustomEvent('fab:page-loaded'));

  assert.equal(chatArea.children.length, 2);

  const vnBubble = chatArea.children[1].querySelector('.voice-note-bubble');
  if (vnBubble) {
    const playBtn = vnBubble.querySelector('.voice-play-btn');
    const audioEl = vnBubble.querySelector('audio');
    playBtn?.dispatchEvent(makeEvent('click'));
    audioEl?.dispatchEvent(makeEvent('loadedmetadata'));
    audioEl?.dispatchEvent(makeEvent('timeupdate'));
    audioEl?.dispatchEvent(makeEvent('ended'));
  }

  document.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
  assert.equal(kpiOverlay.classList.contains('open'), false);
  assert.equal(settingsOverlay.classList.contains('show'), false);
});

test('dashboard.js handles SSE streaming, confirmation, theme/redirect tags and errors', async () => {
  sseQueue.push([
    { type: 'status', message: 'Analyse…' },
    { type: 'text_chunk', text: 'Bonjour ' },
    { type: 'final_response', text: 'Salut [THEME:dark] [REDIRECT:/contacts]' },
    { type: 'error', error: 'Test err' },
  ]);
  window.askAssistant('Bilan');
  await new Promise(r => realSetTimeout(r, 40));
  flushTimeouts();
  assert.equal(globalThis.location.href, '/contacts');

  sseQueue.push([
    { type: 'confirmation_required', message: 'Confirmer ?', query: '{"name":"batch_execute_actions","args":{"actions":[{"name":"add","args":{}}]}}' },
  ]);
  input.value = 'Supprimer';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));
  const lastBubble = chatArea.children[chatArea.children.length - 1];
  lastBubble?.querySelector('.btn-cancel-write')?.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));

  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'a.png', type: 'image/png' }] } }));
  assert.equal(fileChip.classList.contains('show'), true);
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'b.pdf', type: 'application/pdf' }] } }));
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'c.xlsx', type: 'application/vnd.ms-excel' }] } }));
  removeFile.dispatchEvent(makeEvent('click'));
  assert.equal(fileChip.classList.contains('show'), false);

  const modelBubble = chatArea.children.find(b => b.classList.contains('model'));
  if (modelBubble) {
    const copyBtn = createEl('button', { classes: ['btn-copy'], closest: s => s === '.btn-copy' ? copyBtn : modelBubble });
    const speakBtn = createEl('button', { classes: ['btn-speak'], closest: s => s === '.btn-speak' ? speakBtn : modelBubble });
    chatArea.dispatchEvent(makeEvent('click', { target: copyBtn }));
    chatArea.dispatchEvent(makeEvent('click', { target: speakBtn }));
    await new Promise(r => realSetTimeout(r, 10));
    flushTimeouts();
  }

  micBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  stopBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));

  input.dispatchEvent(makeEvent('input'));
  input.dispatchEvent(makeEvent('focus'));
  input.dispatchEvent(makeEvent('blur'));
  flushTimeouts();
  document.dispatchEvent(makeEvent('keydown', { key: '/' }));
  document.dispatchEvent(makeEvent('mousedown', { target: createEl('div') }));

  // Enter submits input
  input.value = 'Enter test';
  sseQueue.push([{ type: 'final_response', text: 'OK enter' }]);
  input.dispatchEvent(makeEvent('keydown', { key: 'Enter', shiftKey: false }));
  await new Promise(r => realSetTimeout(r, 25));

  // File attach inside sendMessage
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'doc.pdf', type: 'application/pdf' }] } }));
  sseQueue.push([{ type: 'text_chunk', text: 'Part1 ' }, { type: 'text_chunk', text: 'Part2' }, { type: 'final_response', text: 'Part1 Part2', history: [{ role: 'model', parts: [{ text: 'Part1 Part2' }] }] }]);
  input.value = 'Lire doc';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));

  // Confirmation required -> non-JSON raw query & confirm path
  sseQueue.push([{ type: 'confirmation_required', message: 'Raw ?', query: 'not-json' }]);
  sseQueue.push([{ type: 'final_response', text: 'Fait sans history' }]);
  input.value = 'Raw';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));
  const rawBubble = chatArea.children[chatArea.children.length - 1];
  rawBubble?.querySelector('.btn-confirm-write')?.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));

  // Audio bubble copy & speak + history with content string
  const audioBubble = chatArea.children.find(b => (b.getAttribute('data-raw-text') || '').startsWith('[AUDIO:'));
  if (audioBubble) {
    const cBtn = createEl('button', { classes: ['btn-copy'], closest: s => s === '.btn-copy' ? cBtn : audioBubble });
    const sBtn = createEl('button', { classes: ['btn-speak'], closest: s => s === '.btn-speak' ? sBtn : audioBubble });
    chatArea.dispatchEvent(makeEvent('click', { target: cBtn }));
    chatArea.dispatchEvent(makeEvent('click', { target: sBtn }));
  }

  // Confirmation required -> confirm path
  sseQueue.push([{ type: 'confirmation_required', message: 'OK ?', query: '{"name":"add_sale","args":{}}' }]);
  sseQueue.push([{ type: 'final_response', text: 'Confirmé !' }]);
  input.value = 'Ajouter';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));
  const cBubble = chatArea.children[chatArea.children.length - 1];
  cBubble?.querySelector('.btn-confirm-write')?.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));

  // Error HTTP + AbortError + network error
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: false, status: 500 });
  input.value = 'Fail';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  globalThis.fetch = async () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e; };
  input.value = 'Abort';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  globalThis.fetch = async () => { throw new Error('offline'); };
  input.value = 'NetErr';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  globalThis.fetch = origFetch;

  // Confirmation with standard JSON tool name (non-batch) & SSE invalid line ignored
  sseQueue.push([{ type: 'status', message: 'Wait' }]);
  const origSseFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true, status: 200,
    body: {
      getReader() {
        let done = false;
        return {
          async read() {
            if (done) return { done: true };
            done = true;
            return { done: false, value: new TextEncoder().encode('data: {bad-json}\n\ndata: {"type":"error","error":"E"}') };
          },
        };
      },
    },
  });
  input.value = 'BadSSE';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 25));
  globalThis.fetch = origSseFetch;

  // FileReader error path during sendMessage
  const OrigFR = globalThis.FileReader;
  globalThis.FileReader = class ErrFR {
    readAsDataURL() { this.error = new Error('read fail'); if (this.onerror) this.onerror(); }
  };
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'bad.txt', type: 'text/plain' }] } }));
  input.value = 'BadFile';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
  globalThis.FileReader = OrigFR;

  // Clipboard fallback & speechSynthesis speaking toggle
  const origClip = navigator.clipboard;
  navigator.clipboard = null;
  globalThis.speechSynthesis.speaking = true;
  const mb = chatArea.children.find(b => b.classList.contains('model'));
  if (mb) {
    const cBtn = createEl('button', { classes: ['btn-copy'], closest: s => s === '.btn-copy' ? cBtn : mb });
    const sBtn = createEl('button', { classes: ['btn-speak'], closest: s => s === '.btn-speak' ? sBtn : mb });
    chatArea.dispatchEvent(makeEvent('click', { target: cBtn }));
    chatArea.dispatchEvent(makeEvent('click', { target: sBtn }));
  }
  navigator.clipboard = origClip;
  globalThis.speechSynthesis.speaking = false;

  // getUserMedia error variants
  for (const errName of ['NotAllowedError', 'NotFoundError', 'NotReadableError', 'OtherError']) {
    navigator.mediaDevices.getUserMedia = async () => { const e = new Error(errName); e.name = errName; throw e; };
    micBtn.dispatchEvent(makeEvent('click'));
    await new Promise(r => realSetTimeout(r, 10));
    flushTimeouts();
  }
  navigator.mediaDevices.getUserMedia = async () => ({ getTracks: () => [{ stop() {} }] });

  const chip = createEl('button', { classes: ['fab-chip-btn'], dataset: { prompt: 'Test chip' } });
  chip.setAttribute('data-prompt', 'Test chip');
  sseQueue.push([{ type: 'final_response', text: 'OK chip' }]);
  document.dispatchEvent(makeEvent('click', { target: chip }));
  await new Promise(r => realSetTimeout(r, 25));

  clearBtn.dispatchEvent(makeEvent('click'));
  assert.equal(chatArea.innerHTML, '');

  // Collapse empty chat on blur/outside mousedown
  input.value = '';
  input.dispatchEvent(makeEvent('blur'));
  flushTimeouts();
  document.dispatchEvent(makeEvent('mousedown', { target: createEl('div') }));

  // Escape closes KPI overlay without closeKpiSheet helper
  kpiOverlay.classList.add('open');
  delete window.closeKpiSheet;
  document.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
  assert.equal(kpiOverlay.classList.contains('open'), false);

  // THEME & REDIRECT markers in final_response + no themeToggleBtn fallback
  elementsById.delete('themeToggleBtnNavbar');
  document.documentElement.setAttribute('data-theme', 'light');
  sseQueue.push([{ type: 'final_response', text: 'Done [THEME:dark] [REDIRECT:/dashboard]' }]);
  input.value = 'Theme';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 25));
  flushTimeouts();
  elementsById.set('themeToggleBtnNavbar', themeToggleBtn);

  // File input variants: empty, image, pdf, excel + remove
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [] } }));
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'a.png', type: 'image/png' }] } }));
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'a.pdf', type: 'application/pdf' }] } }));
  fileInput.dispatchEvent(makeEvent('change', { target: { files: [{ name: 'a.xlsx', type: 'application/vnd.ms-excel' }] } }));
  removeFile.dispatchEvent(makeEvent('click'));

  // Non-base64 audio bubble & voice playback controls (including ended event)
  sseQueue.push([{ type: 'final_response', text: '[AUDIO:https://example.test/v.mp3|Trans]' }]);
  input.value = '[AUDIO:https://example.test/v.mp3|Trans]';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 25));
  const audioEl = chatArea.querySelector('audio');
  const playBtn = chatArea.querySelector('.voice-play-btn');
  if (audioEl) {
    audioEl.dispatchEvent(makeEvent('loadedmetadata'));
    audioEl.dispatchEvent(makeEvent('timeupdate'));
    audioEl.dispatchEvent(makeEvent('ended'));
    if (playBtn) {
      playBtn.dispatchEvent(makeEvent('click'));
      audioEl.paused = false;
      playBtn.dispatchEvent(makeEvent('click'));
    }
  }

  // Markdown: SQL block, generic code block, inline code, bold, italic, link, and aligned table
  const mdRich = [
    'Voici **gras**, *italique*, `code`, [Lien](https://example.test/p) et [Bad](javascript:alert(1))',
    '```sql',
    'SELECT 1;',
    '```',
    '```json',
    '{"ok":true}',
    '```',
    '| ColG | ColC | ColD | Def |',
    '| :--- | :---: | ---: | --- |',
    '| a | b | c | d |',
  ].join('\n');
  sseQueue.push([{ type: 'final_response', text: mdRich }]);
  input.value = 'Markdown';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 25));
  assert.ok(chatArea.children.some(b => String(b.innerHTML).includes('<table') || String(b.children?.[0]?.innerHTML || '').includes('<table') || String(b.children?.[0]?.innerHTML || '').includes('Transparence SQL')));

  // Confirmation bubble: batch_execute_actions -> cancel path
  sseQueue.push([{
    type: 'confirmation_required',
    message: 'Exécuter lot ?',
    query: JSON.stringify({ name: 'batch_execute_actions', args: { actions: [{ name: 'a1', args: { x: 1 } }] } }),
  }]);
  input.value = 'Batch';
  sendBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 30));
  const batchBubble = chatArea.children[chatArea.children.length - 1];
  batchBubble?.querySelector('.btn-cancel-write')?.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 20));
});

test('dashboard.js covers plusBtn recording fallback, focus restore, and KPI date lookup', async () => {
  const { initDashboard } = await import('../static/js/modules/dashboard.js');
  const plusBtn = createEl('button', { id: 'fabPlusBtn', title: 'Plus' });
  plusBtn.setAttribute('data-bs-toggle', 'dropdown');
  const menuMicBtn = createEl('button', { id: 'fabMenuMicBtn' });
  const menuAttachBtn = createEl('button', { id: 'fabMenuAttachBtn' });
  const kpiInput = createEl('input', { id: 'kpiDateInput', value: '2026-12-26' });
  const kpiResult = createEl('div', { id: 'kpiResult' });
  const kpiLabel = createEl('span', { id: 'kpiResultLabel' });
  const kpiValue = createEl('span', { id: 'kpiResultValue' });
  const kpiDate = createEl('span', { id: 'kpiResultDate' });

  elementsById.delete('fabStopBtn');
  elementsById.set('fabPlusBtn', plusBtn);
  elementsById.set('fabMenuMicBtn', menuMicBtn);
  elementsById.set('fabMenuAttachBtn', menuAttachBtn);
  elementsById.set('kpiDateInput', kpiInput);
  elementsById.set('kpiResult', kpiResult);
  elementsById.set('kpiResultLabel', kpiLabel);
  elementsById.set('kpiResultValue', kpiValue);
  elementsById.set('kpiResultDate', kpiDate);

  localMap.set('fab_chat_expanded', 'true');
  localMap.set('fab_assistant_threads', JSON.stringify([
    { id: 't2', title: 'Nouvelle discussion 💬', history: [{ role: 'user', content: 'Un très long message de test qui dépasse vingt-quatre caractères' }] },
  ]));
  localMap.set('fab_assistant_active_thread_id', 't2');

  if (typeof initDashboard === 'function') initDashboard();
  input.dispatchEvent(makeEvent('focus'));
  menuMicBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 15));
  plusBtn.dispatchEvent(makeEvent('click'));
  await new Promise(r => realSetTimeout(r, 15));

  // Reset stopBtn for cleanliness
  elementsById.set('fabStopBtn', stopBtn);
  elementsById.delete('fabPlusBtn');
});

test('main.js bootstraps all modules and reacts to fab:page-loaded', async () => {
  await import('../static/js/main.js');
  await new Promise(r => realSetTimeout(r, 25));
  assert.equal(typeof window.openInvoice, 'function');
  assert.equal(typeof window.getNavSignal, 'function');
  assert.equal(typeof window.abortPreviousPage, 'function');
  document.dispatchEvent(new CustomEvent('fab:page-loaded'));
});

test.after(() => {
  globalThis.setTimeout = realSetTimeout;
  globalThis.clearTimeout = realClearTimeout;
  globalThis.setInterval = realSetInterval;
});
