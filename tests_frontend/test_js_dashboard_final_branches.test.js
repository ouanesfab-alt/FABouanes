/**
 * Fresh-process coverage test for remaining reachable dashboard.js branches:
 * - !hasMediaSupport mic error
 * - loadActiveThread() fallback to first saved thread when activeId is missing
 * - appendConfirmationBubble JSON without .name + confirmation event.history
 * - SSE done with empty last history entry + [THEME:dark] fallback without toggle button
 * - speakBtn text cleanup stripping Copier/Lire labels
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
const origMediaRecorder = globalThis.MediaRecorder;
const origSpeechUtterance = globalThis.SpeechSynthesisUtterance;

const docListeners = new Map();
const elementsById = new Map();
const queryMap = new Map();
const localMap = new Map();
const spokenTexts = [];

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
    textContent: opts.textContent || '',
    innerText: opts.innerText || '',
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
    scrollTo() {},
    click() {
      for (const fn of [...(listeners.get('click') || [])]) fn(makeEvent('click', { target: el }));
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of [...(listeners.get(evt.type) || [])]) fn(evt);
    },
    closest: opts.closest || (() => null),
    querySelector: (sel) => {
      if (sel === '.btn-confirm-yes') return el._confirmYes || null;
      if (sel === '.btn-confirm-no') return el._confirmNo || null;
      return null;
    },
    querySelectorAll: () => [],
  };
  return el;
}

function sseStream(events) {
  const payload = events.map(e => `data: ${JSON.stringify(e)}\n\n`).join('');
  const bytes = new TextEncoder().encode(payload);
  let sent = false;
  return {
    ok: true,
    body: {
      getReader: () => ({
        read: async () => {
          if (sent) return { done: true, value: undefined };
          sent = true;
          return { done: false, value: bytes };
        },
      }),
    },
  };
}

test('dashboard.js covers mic fallback, thread fallback, confirm JSON, SSE theme fallback and speak cleanup', async () => {
  const docEl = makeEl('html', { attrs: { 'data-theme': 'light' } });
  const fakeDoc = {
    documentElement: docEl,
    body: makeEl('body'),
    activeElement: null,
    getElementById: id => elementsById.get(id) || null,
    querySelector: sel => queryMap.get(sel) || null,
    querySelectorAll: () => [],
    createElement: tag => {
      const node = makeEl(tag);
      node._confirmYes = makeEl('button');
      node._confirmNo = makeEl('button');
      return node;
    },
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
  const stopBtn = makeEl('button', { id: 'fabStopBtn' });
  const micBtn = makeEl('button', { id: 'fabMicBtn' });
  const soundwave = makeEl('div', { id: 'fabSoundwave' });
  const fileChip = makeEl('div', { id: 'fabFileChip' });

  Object.entries({
    fabHero: hero,
    fabChatArea: chatArea,
    fabChatInput: input,
    fabSendBtn: sendBtn,
    fabStopBtn: stopBtn,
    fabMicBtn: micBtn,
    fabSoundwave: soundwave,
    fabFileChip: fileChip,
  }).forEach(([k, v]) => elementsById.set(k, v));

  queryMap.set('meta[name="csrf-token"]', makeEl('meta', { attrs: { content: 'tok' } }));
  localMap.set('fab_chat_expanded', 'false');
  // Seed threads WITHOUT active id to cover loadActiveThread fallback to threads[0]
  localMap.set('fab_assistant_threads', JSON.stringify([{ id: 'first_t', title: 'Première', history: [] }]));

  globalThis.document = fakeDoc;
  class FakeUtterance {
    constructor(text) { this.text = text; this.lang = ''; }
  }
  globalThis.SpeechSynthesisUtterance = FakeUtterance;
  globalThis.window = {
    document: fakeDoc,
    location: { href: 'http://127.0.0.1:8000/' },
    addEventListener() {},
    SpeechSynthesisUtterance: FakeUtterance,
    speechSynthesis: {
      speaking: false,
      cancel() {},
      speak(u) { spokenTexts.push(u.text); },
    },
  };
  globalThis.localStorage = {
    getItem: k => (localMap.has(k) ? localMap.get(k) : null),
    setItem: (k, v) => localMap.set(k, String(v)),
    removeItem: k => localMap.delete(k),
  };
  globalThis.setTimeout = fn => { fn(); return 1; };
  globalThis.clearTimeout = () => {};
  // No MediaRecorder / mediaDevices -> !hasMediaSupport
  delete globalThis.MediaRecorder;
  Object.defineProperty(globalThis, 'navigator', { configurable: true, writable: true, value: {} });

  let chatCall = 0;
  globalThis.fetch = async (url) => {
    if (String(url).includes('/api/assistant/threads')) {
      return { ok: true, json: async () => ({ threads: [] }) };
    }
    chatCall += 1;
    if (chatCall === 1) {
      return sseStream([
        {
          type: 'confirmation_required',
          query: '{"raw":true}',
          message: 'Confirmer ?',
          history: [{ role: 'user', parts: [{ text: 'go' }] }],
        },
      ]);
    }
    return sseStream([
      {
        type: 'final_response',
        text: 'Passé en mode sombre [THEME:dark]',
        history: [{ role: 'model', parts: [{ text: '' }] }],
      },
    ]);
  };

  try {
    await import('../static/js/modules/dashboard.js');
    await new Promise(r => origSetTimeout(r, 15));

    // 1. !hasMediaSupport mic click displays HTTPS/localhost message
    micBtn.click();
    assert.ok(input.placeholder.includes('HTTPS') || input.placeholder.includes('assistant IA'));

    // 2. speakBtn strips trailing "Copier Lire" labels
    const bubble = makeEl('div', { innerText: 'Bonjour ERP\nCopier Lire' });
    const speakBtn = makeEl('button', {
      closest: sel => (sel === '.btn-speak' ? speakBtn : sel === '.fab-chat-bubble' ? bubble : null),
    });
    chatArea.dispatchEvent(makeEvent('click', { target: speakBtn }));
    assert.equal(spokenTexts[0], 'Bonjour ERP');

    // 3. Send message triggering confirmation JSON without .name + history update, then cancel
    input.value = 'test confirm';
    sendBtn.click();
    await new Promise(r => origSetTimeout(r, 20));
    const confirmBubble = chatArea.children.find(c => c._confirmNo);
    if (confirmBubble) confirmBubble._confirmNo.click();
    await new Promise(r => origSetTimeout(r, 20));

    // 4. Send message triggering done with empty last history msg + [THEME:dark] without toggle btn
    input.value = 'dark mode';
    sendBtn.click();
    await new Promise(r => origSetTimeout(r, 20));
    assert.equal(docEl.getAttribute('data-theme'), 'dark');
    assert.equal(localMap.get('fab_theme'), 'dark');
  } finally {
    globalThis.window = origWindow;
    globalThis.document = origDocument;
    if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
    globalThis.fetch = origFetch;
    globalThis.localStorage = origLocalStorage;
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    globalThis.MediaRecorder = origMediaRecorder;
    globalThis.SpeechSynthesisUtterance = origSpeechUtterance;
  }
});
