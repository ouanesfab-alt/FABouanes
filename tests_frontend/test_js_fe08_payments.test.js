/**
 * Dedicated G-FE-08 unit test:
 * - forms.js double-submit prevention & resetSubmittingButtons()
 * - forms.js decimal rounding helpers with dot & comma decimals
 * - templates/payment_edit.html CSP-nonce script clears residual sale_link on avance
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');

test('forms.js prevents duplicate POST submit and resets button cleanly', async () => {
  const origDoc = globalThis.document;
  const origWin = globalThis.window;
  const origSetTimeout = globalThis.setTimeout;

  const docListeners = new Map();
  const timers = [];
  const attrs = new Map();
  const btnClasses = new Set();

  const submitBtn = {
    innerHTML: 'Enregistrer',
    disabled: false,
    classList: {
      add: (...c) => c.forEach(x => btnClasses.add(x)),
      remove: (...c) => c.forEach(x => btnClasses.delete(x)),
      contains: c => btnClasses.has(c),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
  };

  const form = {
    method: 'post',
    target: '',
    dataset: {},
    hasAttribute: () => false,
    querySelector: sel => (sel.includes('submit') ? submitBtn : null),
  };

  const fakeDoc = {
    querySelector: () => null,
    querySelectorAll: sel => {
      if (sel.includes('is-loading')) return btnClasses.has('is-loading') ? [submitBtn] : [];
      if (sel.includes('data-submitting')) return form.dataset.submitting === 'true' ? [form] : [];
      return [];
    },
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };

  globalThis.document = fakeDoc;
  globalThis.window = { addEventListener() {} };
  globalThis.setTimeout = (fn, ms) => {
    timers.push({ fn, ms });
    return timers.length;
  };

  try {
    const { initFormsModule, resetSubmittingButtons, toCentsHalfEven, lineTotalCents } =
      await import('../static/js/modules/forms.js');

    assert.equal(toCentsHalfEven('12.50'), 1250);
    assert.equal(toCentsHalfEven('12,50'), 1250);
    assert.equal(lineTotalCents('1', '5,004') * 2, 1000);
    assert.equal(lineTotalCents('2', '5,004'), 1001);

    initFormsModule();

    const makeSubmitEvent = () => {
      let prevented = false;
      let stopped = false;
      return {
        target: form,
        get defaultPrevented() { return prevented; },
        get propagationStopped() { return stopped; },
        preventDefault() { prevented = true; },
        stopPropagation() { stopped = true; },
      };
    };

    const listeners = docListeners.get('submit') || [];
    assert.ok(listeners.length >= 1);

    const first = makeSubmitEvent();
    listeners.forEach(fn => fn(first));
    assert.equal(first.defaultPrevented, false);
    assert.equal(form.dataset.submitting, 'true');
    assert.equal(btnClasses.has('is-loading'), true);
    assert.ok(submitBtn.innerHTML.includes('spinner-border'));

    const second = makeSubmitEvent();
    listeners.forEach(fn => fn(second));
    assert.equal(second.defaultPrevented, true);
    assert.equal(second.propagationStopped, true);

    // Run setTimeout(0) disable callback
    const disableTimer = timers.find(t => t.ms === 0);
    assert.ok(disableTimer);
    disableTimer.fn();
    assert.equal(submitBtn.disabled, true);

    // Reset restores clean interactive state
    resetSubmittingButtons(fakeDoc);
    assert.equal(form.dataset.submitting, 'false');
    assert.equal(submitBtn.disabled, false);
    assert.equal(btnClasses.has('is-loading'), false);
    assert.equal(submitBtn.innerHTML, 'Enregistrer');
  } finally {
    globalThis.document = origDoc;
    globalThis.window = origWin;
    globalThis.setTimeout = origSetTimeout;
  }
});

test('payment_edit.html CSP-nonce script hides sale_link and clears residual value on avance', () => {
  const html = fs.readFileSync(path.join(repoRoot, 'templates', 'payment_edit.html'), 'utf8');
  assert.match(html, /id="paymentSaleWrapper"/);
  assert.match(html, /<script nonce="\{\{ csp_nonce \}\}">/);
  assert.doesNotMatch(html, /\sonchange=|\sonclick=/i);

  const match = html.match(/<script nonce="\{\{ csp_nonce \}\}">([\s\S]*?)<\/script>/);
  assert.ok(match, 'Expected inline CSP-nonce script in payment_edit.html');

  const paymentTypeListeners = [];
  const docListeners = new Map();
  const paymentType = {
    value: 'versement',
    addEventListener: (ev, fn) => { if (ev === 'change') paymentTypeListeners.push(fn); },
  };
  const saleWrapper = { hidden: false };
  const saleSelect = { value: 'finished:42' };
  let errorFocused = false;
  const errorsBox = { focus() { errorFocused = true; } };

  const fakeDoc = {
    addEventListener: (ev, fn) => {
      if (!docListeners.has(ev)) docListeners.set(ev, []);
      docListeners.get(ev).push(fn);
    },
    getElementById: id => ({
      paymentType,
      paymentSaleWrapper: saleWrapper,
      paymentSale: saleSelect,
      paymentErrors: errorsBox,
    }[id] || null),
  };

  new Function('document', match[1])(fakeDoc);
  (docListeners.get('DOMContentLoaded') || []).forEach(fn => fn());

  // Initial targeted versement stays visible with its linked sale
  assert.equal(saleWrapper.hidden, false);
  assert.equal(saleSelect.value, 'finished:42');
  assert.equal(errorFocused, true);

  // Switch to avance clears residual sale_link and hides wrapper
  paymentType.value = 'avance';
  paymentTypeListeners.forEach(fn => fn());
  assert.equal(saleWrapper.hidden, true);
  assert.equal(saleSelect.value, '');

  // Switch back to versement shows wrapper with no residual sale_link
  paymentType.value = 'versement';
  paymentTypeListeners.forEach(fn => fn());
  assert.equal(saleWrapper.hidden, false);
  assert.equal(saleSelect.value, '');
});
