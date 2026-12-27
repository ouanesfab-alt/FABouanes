/**
 * G-COMPLEX-4 branch coverage boost (fresh Node test worker, zero ?t= cache busting):
 * - dashboard.js: btn-copy audio/fallback/clipboard-reject, btn-speak speaking/onend/onerror/missing-API
 * - layout.js: native Bootstrap Dropdown path
 * - instantNav.js: destroyInstantNavModule() cleanup of hover timer and rainbow style node
 */

import test from 'node:test';
import assert from 'node:assert/strict';

test('G-COMPLEX-4: dashboard.js copy/speak audio fallbacks, missing bubble guards, and speechSynthesis lifecycle', async () => {
  const origWindow = globalThis.window;
  const origDocument = globalThis.document;
  const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const origLocalStorage = globalThis.localStorage;
  const origFetch = globalThis.fetch;
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const origUtterance = globalThis.SpeechSynthesisUtterance;

  const docListeners = new Map();
  const elementsById = new Map();
  const localMap = new Map();
  let spokenUtterance = null;
  let canceled = false;
  let execCopied = false;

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
    const el = {
      tagName: tag.toUpperCase(),
      id: opts.id || '',
      value: opts.value ?? '',
      textContent: opts.textContent || '',
      innerText: opts.innerText || '',
      innerHTML: opts.innerHTML || '',
      style: { display: '', position: '', opacity: '' },
      dataset: { ...(opts.dataset || {}) },
      parentNode: null,
      classList: {
        add: (...ns) => ns.forEach(n => classes.add(n)),
        remove: (...ns) => ns.forEach(n => classes.delete(n)),
        contains: n => classes.has(n),
      },
      setAttribute: (k, v) => attrs.set(k, String(v)),
      getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
      hasAttribute: k => attrs.has(k),
      removeAttribute: k => attrs.delete(k),
      appendChild(c) { c.parentNode = el; return c; },
      remove() { el.removed = true; },
      select() {},
      focus() {},
      scrollTo() {},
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

  const hero = makeEl('div', { id: 'fabHero' });
  const chatArea = makeEl('div', { id: 'fabChatArea' });
  const input = makeEl('textarea', { id: 'fabChatInput' });
  const sendBtn = makeEl('button', { id: 'fabSendBtn' });
  elementsById.set('fabHero', hero);
  elementsById.set('fabChatArea', chatArea);
  elementsById.set('fabChatInput', input);
  elementsById.set('fabSendBtn', sendBtn);

  const fakeDoc = {
    documentElement: makeEl('html', { attrs: { 'data-theme': 'light' } }),
    body: makeEl('body'),
    activeElement: null,
    getElementById: id => elementsById.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeEl(tag),
    execCommand: cmd => { if (cmd === 'copy') { execCopied = true; return true; } return false; },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of [...(docListeners.get(evt.type) || [])]) fn(evt);
    },
  };

  const speechSynth = {
    speaking: false,
    speak(u) { spokenUtterance = u; speechSynth.speaking = true; },
    cancel() { canceled = true; speechSynth.speaking = false; },
  };
  class FakeUtterance {
    constructor(text) { this.text = text; this.lang = ''; }
  }

  globalThis.document = fakeDoc;
  globalThis.SpeechSynthesisUtterance = FakeUtterance;
  globalThis.window = {
    document: fakeDoc,
    location: { href: 'http://127.0.0.1:8000/' },
    addEventListener() {},
    speechSynthesis: speechSynth,
    SpeechSynthesisUtterance: FakeUtterance,
  };
  globalThis.localStorage = {
    getItem: k => (localMap.has(k) ? localMap.get(k) : null),
    setItem: (k, v) => localMap.set(k, String(v)),
    removeItem: k => localMap.delete(k),
  };
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ threads: [] }) });
  globalThis.setTimeout = fn => { fn(); return 1; };
  globalThis.clearTimeout = () => {};
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    writable: true,
    value: {
      clipboard: {
        writeText: async () => { throw new Error('clipboard denied'); },
      },
    },
  });

  try {
    await import('../static/js/modules/dashboard.js');

    // 1. Copy/speak with no .fab-chat-bubble ancestor -> safe early return
    const orphanCopy = makeEl('button', { closest: sel => (sel === '.btn-copy' ? orphanCopy : null) });
    chatArea.dispatchEvent(makeEvent('click', { target: orphanCopy }));
    const orphanSpeak = makeEl('button', { closest: sel => (sel === '.btn-speak' ? orphanSpeak : null) });
    chatArea.dispatchEvent(makeEvent('click', { target: orphanSpeak }));

    // 2. Copy with [AUDIO:...|caption] and clipboard rejection -> falls back to execCommand('copy')
    const audioBubble = makeEl('div', {
      attrs: { 'data-raw-text': '[AUDIO:data:audio/webm;base64,AAAA|]' },
      innerText: 'fallback',
    });
    const copyBtn = makeEl('button', {
      innerHTML: 'Copier',
      closest: sel => (sel === '.btn-copy' ? copyBtn : sel === '.fab-chat-bubble' ? audioBubble : null),
    });
    chatArea.dispatchEvent(makeEvent('click', { target: copyBtn }));
    await new Promise(r => origSetTimeout(r, 10));
    assert.equal(execCopied, true);

    // 3. Copy plain text when navigator.clipboard is absent
    delete globalThis.navigator.clipboard;
    execCopied = false;
    const textBubble = makeEl('div', { innerText: 'Bonjour\nCopier\nLire' });
    const copyBtn2 = makeEl('button', {
      innerHTML: 'Copier',
      closest: sel => (sel === '.btn-copy' ? copyBtn2 : sel === '.fab-chat-bubble' ? textBubble : null),
    });
    chatArea.dispatchEvent(makeEvent('click', { target: copyBtn2 }));
    assert.equal(execCopied, true);

    // 4. Speak audio bubble -> starts speaking -> onend/onerror -> second click cancels
    const speakBtn = makeEl('button', {
      innerHTML: 'Lire',
      closest: sel => (sel === '.btn-speak' ? speakBtn : sel === '.fab-chat-bubble' ? audioBubble : null),
    });
    chatArea.dispatchEvent(makeEvent('click', { target: speakBtn }));
    assert.ok(spokenUtterance && spokenUtterance.text === 'Message vocal');
    assert.ok(speakBtn.innerHTML.includes('Arrêter'));
    spokenUtterance.onend();
    assert.ok(speakBtn.innerHTML.includes('Lire'));
    spokenUtterance.onerror();
    assert.ok(speakBtn.innerHTML.includes('Lire'));
    // Toggle cancel while speaking
    speechSynth.speaking = true;
    chatArea.dispatchEvent(makeEvent('click', { target: speakBtn }));
    assert.equal(canceled, true);

    // 5. Missing SpeechSynthesisUtterance -> safe early return
    delete globalThis.window.SpeechSynthesisUtterance;
    delete globalThis.SpeechSynthesisUtterance;
    chatArea.dispatchEvent(makeEvent('click', { target: speakBtn }));
  } finally {
    globalThis.window = origWindow;
    globalThis.document = origDocument;
    if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
    else delete globalThis.navigator;
    globalThis.localStorage = origLocalStorage;
    globalThis.fetch = origFetch;
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    globalThis.SpeechSynthesisUtterance = origUtterance;
  }
});

test('G-COMPLEX-4: instantNav.js destroys pending hover timer and rainbow style node', async () => {
  const origWindow = globalThis.window;
  const origDocument = globalThis.document;
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const origUtterance = globalThis.SpeechSynthesisUtterance;
  const origRAF = globalThis.requestAnimationFrame;

  const docListeners = new Map();
  let clearedTimerId = null;
  let styleRemoved = false;

  const rainbowStyle = {
    id: 'rainbow-nav-style',
    parentNode: { removeChild: () => { styleRemoved = true; } },
  };
  const fakeDoc = {
    head: { appendChild() {} },
    body: { appendChild() {}, classList: { contains: () => false, add() {}, remove() {} } },
    documentElement: { setAttribute() {} },
    getElementById: id => (id === 'rainbow-nav-style' ? rainbowStyle : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => ({ style: {}, classList: { add() {}, remove() {} }, setAttribute() {}, addEventListener() {}, remove() {} }),
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener() {},
  };

  globalThis.document = fakeDoc;
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:8000', href: 'http://127.0.0.1:8000/', replace() {} },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    requestAnimationFrame: fn => fn(),
  };
  globalThis.requestAnimationFrame = fn => fn();
  globalThis.setTimeout = () => 99;
  globalThis.clearTimeout = id => { clearedTimerId = id; };

  try {
    const mod = await import('../static/js/modules/instantNav.js');
    mod.initInstantNavModule();

    // Trigger mouseover on eligible internal link to schedule _hoverTimer = 99
    const link = {
      tagName: 'A',
      href: 'http://127.0.0.1:8000/clients',
      origin: 'http://127.0.0.1:8000',
      pathname: '/clients',
      classList: { contains: () => false },
      getAttribute: k => (k === 'href' ? '/clients' : null),
      hasAttribute: () => false,
    };
    const overHandlers = docListeners.get('mouseover') || [];
    overHandlers.forEach(fn => fn({ type: 'mouseover', target: { closest: () => link } }));

    mod.destroyInstantNavModule();
    assert.equal(clearedTimerId, 99);
    assert.equal(styleRemoved, true);
  } finally {
    globalThis.window = origWindow;
    globalThis.document = origDocument;
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    globalThis.requestAnimationFrame = origRAF;
  }
});

test('G-COMPLEX-4: layout.js delegates cleanly to native Bootstrap Dropdown instance', async () => {
  const origWindow = globalThis.window;
  const origDocument = globalThis.document;
  const docListeners = new Map();
  let bootstrapCalled = false;

  const trigger = {
    classList: { contains: () => false },
    setAttribute() {},
    closest: sel => (sel.includes('data-bs-toggle') ? trigger : null),
    parentElement: null,
  };
  const fakeDoc = {
    body: { classList: { add() {}, remove() {}, contains: () => false } },
    documentElement: { getAttribute: () => 'light' },
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener() {},
  };

  globalThis.document = fakeDoc;
  globalThis.window = {
    location: { pathname: '/dashboard' },
    innerWidth: 1280,
    addEventListener() {},
    bootstrap: {
      Dropdown: {
        getOrCreateInstance: () => {
          bootstrapCalled = true;
          return { toggle() {} };
        },
      },
    },
  };

  try {
    const { initLayoutModule } = await import('../static/js/modules/layout.js');
    initLayoutModule();
    const clickHandlers = docListeners.get('click') || [];
    clickHandlers.forEach(fn => fn({ target: trigger, preventDefault() {}, stopPropagation() {} }));
    assert.equal(bootstrapCalled, true);
  } finally {
    globalThis.window = origWindow;
    globalThis.document = origDocument;
  }
});
