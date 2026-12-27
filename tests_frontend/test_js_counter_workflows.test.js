import test from 'node:test';
import assert from 'node:assert/strict';

const listeners = new Map();
const fields = new Map();
const lists = new Map();
globalThis.window = globalThis;
globalThis.document = {
  readyState: 'complete',
  addEventListener(name, callback) {
    if (!listeners.has(name)) listeners.set(name, []);
    listeners.get(name).push(callback);
  },
  getElementById: name => fields.get(name),
  querySelector: name => fields.get(name),
  querySelectorAll: name => lists.get(name) || [],
};
window.addEventListener = document.addEventListener;
const dispatch = (name, event) => listeners.get(name).forEach(callback => callback(event));
const forms = await import('../static/js/modules/forms.js');

test('client advance, debt and cash sale display the correct available credit', () => {
  const badge = { style: {} };
  const option = { value: '12', dataset: { balance: '-5,00' } };
  const field = { selectedOptions: [option], closest: () => null };
  fields.set('paymentEditClientCreditBadge', badge);
  const refresh = () => forms.updateClientCreditStatus(field);
  refresh();
  assert.match(badge.innerHTML, /Avance disponible/);
  option.dataset.balance = '0';
  refresh();
  assert.match(badge.innerHTML, /aucun encours/);
  option.dataset.balance = '5,01';
  refresh();
  assert.match(badge.innerHTML, /Créance client/);
  option.dataset.creditLimit = '10';
  fields.set('#saleDocumentTotal', {dataset: {}, value: '6,25 DA'});
  fields.set('saleEditTypeSelect', {value: 'dette'});
  refresh();
  assert.match(badge.innerHTML, /allow_overlimit/);
  fields.get('saleEditTypeSelect').value = 'cash';
  refresh();
  assert.match(badge.innerHTML, /4,99 DA/);
  fields.get('saleEditTypeSelect').value = 'credit';
  fields.get('#saleDocumentTotal').dataset = { totalCents: 'invalid' };
  refresh();
  assert.match(badge.innerHTML, /4,99 DA/);
  field.selectedOptions = null;
  refresh();
  assert.equal(badge.style.display, 'none');
  fields.clear();
  refresh();
});

test('invalid decimal entries do not propagate NaN or change the rounding boundary', () => {
  for (const invalid of ['', null, undefined, ' ', '1,2.3', 'NaN']) {
    assert.equal(forms.toCentsHalfEven(invalid), 0);
    assert.equal(forms.lineTotalCents(invalid, '10'), 0);
    assert.equal(forms.lineTotalCents('10', invalid), 0);
  }
  assert.equal(forms.toCentsHalfEven('1 234,566'), 123457);
  assert.equal(forms.lineTotalCents('-2', '1.008'), -202);
});

test('purchase keyboard moves across one line, respects modifiers and adds one line', context => {
  forms.initFormsModule();
  forms.initFormsModule();
  const focus = [];
  const row = {querySelector: selector => ({focus: () => focus.push(selector.includes('qty') ? 'qty' : 'price')})};
  const enter = (name, modifiers = {}) => {
    const target = {classList: {contains: value => value === name}, closest: selector => selector.endsWith('grid') ? row : null};
    dispatch('keydown', {key: 'Enter', target, preventDefault() {}, ...modifiers});
  };
  context.mock.method(globalThis, 'setTimeout', callback => callback());
  fields.set('addPurchaseLine', {click: () => focus.push('add')});
  fields.set('purchaseLines', {querySelectorAll: () => [{querySelector: () => ({focus: () => focus.push('next')})}]});
  for (const modifier of ['shiftKey', 'ctrlKey', 'altKey', 'metaKey']) enter('purchase-price', {[modifier]: true});
  enter('purchase-material');
  enter('purchase-qty');
  enter('purchase-price');
  assert.deepEqual(focus, ['qty', 'price', 'add', 'next']);
  fields.clear();
});

test('single-entry dashboard palette stays usable on navigation and repeated clicks', async context => {
  const style = {setProperty(name, value) { this[name] = value; }};
  const logo = {style, setAttribute() {}};
  lists.set('.fab-logo-text-main, .nav-brand-title', [logo]);
  lists.set('.fab-logo-text-main, .nav-brand-title, .page-title-main', [logo]);
  lists.set('.nav-brand-title, .nav-brand-text, .fab-logo-text-main', [logo]);
  const intervals = [];
  context.mock.method(globalThis, 'setInterval', callback => intervals.push(callback));
  context.mock.method(globalThis, 'setTimeout', callback => callback());
  context.mock.method(globalThis, 'fetch', async () => Response.json({
    colors: ['#162031'], fonts: [{stack: 'Georgia'}],
  }));
  await import('../static/js/modules/dashboard-fonts.js');
  await new Promise(resolve => setImmediate(resolve));
  dispatch('fab:page-loaded', {});
  dispatch('click', {target: {closest: () => null}});
  assert.equal(intervals.length, 2);
  intervals.forEach(callback => callback());
  assert.equal(style.color, '#162031');
  assert.equal(style['font-family'], 'Georgia');
});
