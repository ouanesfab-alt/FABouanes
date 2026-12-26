/**
 * Frontend JavaScript Unit Test Suite (Node.js test runner)
 * Tests main.js, static/js/modules/*, offline-db.js, offline-sync.js, sw.js, manifest.json, CSP & scroll rules
 */

import test from 'node:test';
import {spawnSync} from 'node:child_process';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';

// Mock Browser Window and DOM Environment
globalThis.window = globalThis;
globalThis.document = {
    readyState: 'complete',
    addEventListener: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => ({
        tagName: tag.toUpperCase(),
        setAttribute: () => {},
        getAttribute: () => null,
        appendChild: () => {},
        classList: { add: () => {}, remove: () => {}, contains: () => false },
        style: {},
    }),
    body: {
        appendChild: () => {},
        classList: { add: () => {}, remove: () => {} },
    },
};
Object.defineProperty(globalThis, 'navigator', {
    value: {
        serviceWorker: {
            register: async () => ({ scope: '/' }),
            addEventListener: () => {},
        },
        onLine: true,
    },
    writable: true,
    configurable: true,
});

globalThis.localStorage = {
    _data: {},
    getItem(key) { return this._data[key] || null; },
    setItem(key, val) { this._data[key] = String(val); },
    removeItem(key) { delete this._data[key]; },
    clear() { this._data = {}; },
};

test('Manifest JSON is valid', () => {
    const manifestPath = path.join(process.cwd(), 'static', 'manifest.json');
    assert.strictEqual(fs.existsSync(manifestPath), true);
    const content = fs.readFileSync(manifestPath, 'utf8');
    const json = JSON.parse(content);
    assert.strictEqual(typeof json.name, 'string');
    assert.strictEqual(typeof json.start_url, 'string');
});

test('Service Worker sw.js syntax and structure', () => {
    const swPath = path.join(process.cwd(), 'static', 'sw.js');
    assert.strictEqual(fs.existsSync(swPath), true);
    const code = fs.readFileSync(swPath, 'utf8');
    assert.strictEqual(code.includes('CACHE_NAME'), true);
    assert.strictEqual(code.includes('install'), true);
    assert.strictEqual(code.includes('fetch'), true);
});

test('Modules and offline scripts exist and parse as JavaScript modules', () => {
    const directory = 'static/js/modules';
    const modules = fs.readdirSync(directory).filter(name => name.endsWith('.js'));
    assert.ok(modules.length > 0);
    for (const file of [...modules.map(name => path.join(directory, name)),
        'static/js/offline-sync.js', 'static/js/offline-db.js']) {
        const input = fs.readFileSync(file, 'utf8');
        assert.ok(input.trim(), file);
        const result = spawnSync(process.execPath, ['--input-type=module', '--check'], {input, encoding: 'utf8'});
        assert.equal(result.status, 0, file + ' ' + result.stderr);
    }
});

function offlineQueue(operations, fetch, elements = {}) {
    const changes = [];
    const storage = {
        getOperationsByStatus: async status => operations.filter(op => op.status === status),
        updateOperationStatus: async (id, status) => changes.push([id, status]),
        countPending: async () => 0,
        countConflicts: async () => changes.filter(([, status]) => status === 'conflict').length,
    };
    const source = fs.readFileSync('static/js/offline-sync.js', 'utf8')
        .replace(/import\s*\{([^}]+)\}\s*from '\.\/offline-db.js';/, 'const {$1} = storage;')
        .replace(/^export /gm, '');
    const init = new Function('storage', 'navigator', 'document', 'fetch', 'setTimeout', 'window', 'setInterval',
        source + '\nreturn {syncOperationsBulk, syncPendingOperations, initOfflineSync, cacheReferenceData};');
    const dom = {...document, getElementById: id => elements[id], body: {appendChild() {}, classList: {contains: () => true}}};
    return {...init(storage, {onLine: true}, dom, fetch, () => {}, {addEventListener() {}}, () => {}), changes};
}

test('cacheReferenceData skips /api/v1 prefetch on web session without Bearer token and preserves offline sync', async () => {
    const requestedUrls = [];
    const storage = {
        getOperationsByStatus: async () => [{id: 11, status: 'pending', mutation_id: 'sale-11', type: 'create_sale'}],
        updateOperationStatus: async () => {},
        countPending: async () => 1,
        countConflicts: async () => 0,
        cacheRefData: async () => {},
    };
    const source = fs.readFileSync('static/js/offline-sync.js', 'utf8')
        .replace(/import\s*\{([^}]+)\}\s*from '\.\/offline-db.js';/, 'const {$1} = storage;')
        .replace(/^export /gm, '');
    const init = new Function('storage', 'navigator', 'document', 'fetch', 'setTimeout', 'window', 'setInterval',
        source + '\nreturn {initOfflineSync, cacheReferenceData, syncPendingOperations};');
    const dom = {...document, getElementById: () => null, body: {appendChild() {}, classList: {contains: () => false}}};
    const mockFetch = async (url, opts) => {
        requestedUrls.push({url: String(url), auth: opts?.headers?.Authorization || ''});
        if (String(url).includes('/offline/sync')) {
            return Response.json({ok: true, mutation_id: 'sale-11'});
        }
        return Response.json({data: [], meta: {returned: 0, total: 0}});
    };
    const mod = init(storage, {onLine: true}, dom, mockFetch, () => {}, {addEventListener() {}}, () => {});
    const skipRes = await mod.cacheReferenceData();
    assert.equal(skipRes.skipped, true);
    assert.equal(skipRes.reason, 'no-bearer-token');
    assert.equal(requestedUrls.length, 0);

    mod.initOfflineSync();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requestedUrls.filter(r => r.url.startsWith('/api/v1/')).length, 0);

    const syncRes = await mod.syncPendingOperations();
    assert.equal(syncRes.synced, 1);

    await mod.cacheReferenceData({authorization: 'Bearer synthetic-token'});
    const refCalls = requestedUrls.filter(r => r.url.startsWith('/api/v1/'));
    assert.equal(refCalls.length, 4);
    assert.ok(refCalls.every(r => r.auth === 'Bearer synthetic-token'));
});

test('Manual sync keeps a validation conflict visible instead of announcing success', async () => {
    const classes = new Set();
    const pill = {
        dataset: {},
        classList: {
            add: name => classes.add(name),
            remove: (...names) => names.forEach(name => classes.delete(name)),
            contains: name => classes.has(name),
        },
        setAttribute() {},
        addEventListener(name, handler) { this[name] = handler; },
    };
    const label = {};
    const queue = offlineQueue([{id: 7, status: 'pending', mutation_id: 'sale-7'}],
        async () => Response.json({status: 'conflict'}, {status: 409}),
        {navNetworkStatus: pill, networkPillLabel: label});
    queue.initOfflineSync();
    await pill.click({preventDefault() {}});
    assert.deepEqual(queue.changes, [[7, 'conflict']]);
    assert.equal(label.textContent, '1 conflit(s)');
    assert.equal(classes.has('is-success'), false);
});

test('Offline bulk matches receipts by mutation ID even when reversed or missing', async () => {
    const operations = ['alpha', 'beta', 'gamma'].map((mutation_id, id) => ({id, mutation_id, type: 'create_sale'}));
    const queue = offlineQueue(operations, async () => Response.json({results: [
        {mutation_id: 'beta', status: 'synced', status_code: 200},
        {mutation_id: 'gamma', status: 'conflict', status_code: 422},
    ]}));
    await queue.syncOperationsBulk(operations);
    assert.deepEqual(queue.changes, [[1, 'synced'], [2, 'conflict']]);
});

test('Offline bulk never confirms a staged mutation as final', async () => {
    const operations = [{id: 42, mutation_id: 'sale-42'}];
    const queue = offlineQueue(operations, async () => Response.json({results: [
        {mutation_id: 'sale-42', status: 'staged', status_code: 202},
    ]}));
    await queue.syncOperationsBulk(operations);
    assert.deepEqual(queue.changes, []);
});

test('Offline single operation requires a matching receipt and coalesces double clicks', async () => {
    const operations = [{id: 9, status: 'pending', mutation_id: 'sale-9', type: 'create_sale'}];
    for (const [body, expected] of [
        ['<html>login</html>', 'pending'],
        [{ok: true, mutation_id: 'other'}, 'pending'],
        [{ok: false, mutation_id: 'sale-9'}, 'pending'],
        [{ok: true, mutation_id: 'sale-9'}, 'synced'],
    ]) {
        let calls = 0;
        const queue = offlineQueue(operations, async () => {
            calls++;
            return typeof body === 'string' ? new Response(body) : Response.json(body);
        });
        const [result] = await Promise.all([queue.syncPendingOperations(), queue.syncPendingOperations()]);
        assert.equal(calls, 1);
        assert.deepEqual(queue.changes, [[9, expected]]);
        assert.equal(result.synced, expected === 'synced' ? 1 : 0);
    }
});

async function loadForms(context) {
    const listeners = {};
    context.mock.method(document, 'addEventListener', (name, handler) => { listeners[name] = handler; });
    const previous = window.addEventListener;
    window.addEventListener = document.addEventListener;
    context.after(() => { window.addEventListener = previous; });
    const formsUrl = pathToFileURL(path.resolve('static/js/modules/forms.js')).href;
    const forms = await import(`${formsUrl}?t=${encodeURIComponent(context.name)}`);
    return {forms, listeners};
}

test('forms only initializes empty dates on write forms', async context => {
    const {forms} = await loadForms(context);
    const input = (method, value, dataset = {}) => ({value, dataset, closest: () => ({method})});
    const dates = [input('post', '2025-01-02'), input('get', ''), input('post', '', {noAutoDate: '1'}), input('post', '')];
    context.mock.method(document, 'querySelectorAll', selector => selector === 'input[type="date"]' ? dates : []);
    window.getLocalDateISO = () => '2026-03-10';
    context.after(() => { delete window.getLocalDateISO; });
    forms.initFormsModule();
    assert.deepEqual(dates.map(field => field.value), ['2025-01-02', '', '', '2026-03-10']);
});

test('credit projection compares cents and respects a disabled limit', async context => {
    const {forms} = await loadForms(context);
    const badge = {style: {}};
    const option = {value: '1', dataset: {balance: '0.10', creditLimit: '0.30'}};
    const fields = {
        '.client-credit-badge': badge,
        '#saleDocumentTotal': {textContent: '0,20 DA', dataset: {}},
        'select[name="sale_type"]': {value: 'credit'},
    };
    const client = {selectedOptions: [option], closest: () => ({querySelector: selector => fields[selector]})};
    forms.updateClientCreditStatus(client);
    assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);
    fields['#saleDocumentTotal'].textContent = '0,21 DA';
    forms.updateClientCreditStatus(client);
    assert.match(badge.innerHTML, /allow_overlimit/);
    option.dataset.creditLimit = '0.00';
    forms.updateClientCreditStatus(client);
    assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);
    option.value = '';
    forms.updateClientCreditStatus(client);
    assert.equal(badge.style.display, 'none');

    // Half-cent ROUND_HALF_EVEN precision (Codex FE-02-C contract from API_CONTRACTS.md)
    assert.equal(forms.lineTotalCents('1', '5,004') + forms.lineTotalCents('1', '5,004'), 1000);
    assert.equal(forms.lineTotalCents('2', '5,004'), 1001);
    assert.equal(forms.lineTotalCents('1', '5,005'), 500);
    assert.equal(forms.lineTotalCents('1', '5,015'), 502);
    assert.equal(forms.toCentsHalfEven('1,005'), 100);
    assert.equal(forms.toCentsHalfEven('1,015'), 102);
    assert.equal(forms.toCentsHalfEven('-5,015'), -502);

    // Badge respects exact integer data-total-cents and ROUND_HALF_EVEN tie
    option.value = '1';
    option.dataset.balance = '0.00';
    option.dataset.creditLimit = '10.00';
    fields['#saleDocumentTotal'].dataset = {totalCents: '1000'};
    fields['#saleDocumentTotal'].textContent = '10,00 DA';
    forms.updateClientCreditStatus(client);
    assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);
    fields['#saleDocumentTotal'].dataset = {totalCents: '1001'};
    fields['#saleDocumentTotal'].textContent = '10,01 DA';
    forms.updateClientCreditStatus(client);
    assert.match(badge.innerHTML, /allow_overlimit/);
    delete fields['#saleDocumentTotal'].dataset.totalCents;

    // initFormsModule initializes pre-selected credit badge on edit pages
    badge.style.display = 'none';
    badge.innerHTML = '';
    fields['#saleDocumentTotal'].textContent = '10,00 DA';
    option.dataset.balance = '15.00';
    option.dataset.creditLimit = '25.00';
    const preselected = {
        value: '1',
        selectedOptions: [option],
        closest: () => ({querySelector: selector => fields[selector]}),
    };
    context.mock.method(document, 'querySelectorAll', selector => selector === 'select[name="client_id"]' ? [preselected] : []);
    forms.initFormsModule();
    assert.equal(badge.style.display, 'block');
    assert.match(badge.innerHTML, /15,00 DA/);
    assert.doesNotMatch(badge.innerHTML, /allow_overlimit/);
});

test('api.js exports dynamic getCsrfToken helper', () => {
    const apiPath = path.join(process.cwd(), 'static', 'js', 'modules', 'api.js');
    const code = fs.readFileSync(apiPath, 'utf8');
    assert.strictEqual(code.includes('export function getCsrfToken()'), true);
    assert.strictEqual(code.includes('window.fabCsrfToken'), true);
});

test('shortcuts.js resolves Ctrl+K search and Ctrl+J assistant', () => {
    const shortcutsPath = path.join(process.cwd(), 'static', 'js', 'modules', 'shortcuts.js');
    const code = fs.readFileSync(shortcutsPath, 'utf8');
    assert.strictEqual(code.includes("e.key.toLowerCase() === 'k'"), true);
    assert.strictEqual(code.includes("e.key.toLowerCase() === 'j'"), true);
    assert.strictEqual(code.includes('openSearch'), true);
});

test('sw.js safely handles cache-first and background revalidation', () => {
    const swPath = path.join(process.cwd(), 'static', 'sw.js');
    const code = fs.readFileSync(swPath, 'utf8');
    assert.strictEqual(code.includes('fetchPromise.catch('), true);
    assert.strictEqual(!code.includes('.catch(() => null);'), true);
});

test('instantNav.js provides AbortController, destroyAllCharts and fab:page-loaded lifecycle', () => {
    const instantNavPath = path.join(process.cwd(), 'static', 'js', 'modules', 'instantNav.js');
    const code = fs.readFileSync(instantNavPath, 'utf8');
    assert.strictEqual(code.includes('export function abortPreviousPage()'), true);
    assert.strictEqual(code.includes('export function getNavSignal()'), true);
    assert.strictEqual(code.includes('export function destroyAllCharts()'), true);
    assert.strictEqual(code.includes('fab:page-loaded'), true);
});

test('dashboard.js exports destroyDashboardCharts and listens to fab:page-loaded', () => {
    const dashboardPath = path.join(process.cwd(), 'static', 'js', 'modules', 'dashboard.js');
    const code = fs.readFileSync(dashboardPath, 'utf8');
    assert.strictEqual(code.includes('export function destroyDashboardCharts()'), true);
    assert.strictEqual(code.includes('window.destroyDashboardCharts = destroyDashboardCharts'), true);
    assert.strictEqual(code.includes('fab:page-loaded'), true);
});

test('main.js handles fab:page-loaded event to reinitialize modules', () => {
    const mainPath = path.join(process.cwd(), 'static', 'js', 'main.js');
    const code = fs.readFileSync(mainPath, 'utf8');
    assert.strictEqual(code.includes("addEventListener('fab:page-loaded'"), true);
    assert.strictEqual(code.includes('initFormsModule()'), true);
    assert.strictEqual(code.includes('initTablesModule()'), true);
});

test('pageshow restores submit button and clears duplicate submission lock', async context => {
    const {listeners} = await loadForms(context);
    const classes = new Set(['is-loading', 'disabled']);
    const button = {
        disabled: true, innerHTML: 'loading', getAttribute: () => 'Valider',
        classList: {remove: (...names) => names.forEach(name => classes.delete(name))},
    };
    const form = {dataset: {submitting: 'true'}};
    context.mock.method(document, 'querySelectorAll', selector => selector.startsWith('button') ? [button] : [form]);
    listeners.pageshow();
    assert.equal(form.dataset.submitting, 'false');
    assert.equal(button.innerHTML, 'Valider');
    assert.equal(button.disabled, false);
    assert.equal(classes.size, 0);
});

test('api.js showToast unifies with #toastContainer and binds to window.showToast', () => {
    const apiPath = path.join(process.cwd(), 'static', 'js', 'modules', 'api.js');
    const code = fs.readFileSync(apiPath, 'utf8');
    assert.strictEqual(code.includes('toastContainer'), true);
    assert.strictEqual(code.includes('window.showToast = showToast'), true);
});

test('dashboard-fonts.js is lightweight, offline-ready corporate typography (< 10 KB)', () => {
    const fontsPath = path.join(process.cwd(), 'static', 'js', 'modules', 'dashboard-fonts.js');
    const stats = fs.statSync(fontsPath);
    assert.ok(stats.size < 10000, 'dashboard-fonts.js should be lightweight (< 10KB)');
    const code = fs.readFileSync(fontsPath, 'utf8');
    assert.strictEqual(code.includes('EXECUTIVE_FONTS'), true);
});

test('tables.js has no fitTableWraps trap and app.css keeps table scroll chaining enabled', () => {
    const tablesPath = path.join(process.cwd(), 'static', 'js', 'modules', 'tables.js');
    const tablesCode = fs.readFileSync(tablesPath, 'utf8');
    assert.strictEqual(tablesCode.includes('fitTableWraps'), false, 'fitTableWraps must stay removed');

    const cssPath = path.join(process.cwd(), 'static', 'css', 'app.css');
    const cssCode = fs.readFileSync(cssPath, 'utf8');
    assert.strictEqual(cssCode.includes('overscroll-behavior-y: auto !important;'), true);
    assert.strictEqual(cssCode.includes('max-height: none !important;'), true);
});

test('HTML templates contain zero inline event handlers (strict CSP)', () => {
    const walk = (dir) => {
        const out = [];
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) out.push(...walk(full));
            else if (entry.name.endsWith('.html')) out.push(full);
        }
        return out;
    };
    const inlineHandlerRe = /\bon(?:click|change|submit|input|keydown|keyup|load)\s*=/i;
    const violations = [];
    for (const file of walk(path.join(process.cwd(), 'templates'))) {
        const text = fs.readFileSync(file, 'utf8');
        if (inlineHandlerRe.test(text)) violations.push(path.relative(process.cwd(), file));
    }
    assert.deepStrictEqual(violations, [], `Inline CSP-blocked handlers found: ${violations.join(', ')}`);
});

test('Production CSS bundle exists and has balanced braces', () => {
    const bundlePath = path.join(process.cwd(), 'static', 'dist', 'bundle.min.css');
    assert.strictEqual(fs.existsSync(bundlePath), true);
    const css = fs.readFileSync(bundlePath, 'utf8');
    const open = (css.match(/\{/g) || []).length;
    const close = (css.match(/\}/g) || []).length;
    assert.ok(open > 100 && open === close, `Unbalanced CSS braces: ${open}/${close}`);
});

test('All target=_blank links include rel=noopener and templates avoid raw alert()', () => {
    const walk = (dir) => {
        const out = [];
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) out.push(...walk(full));
            else if (entry.name.endsWith('.html')) out.push(full);
        }
        return out;
    };
    const blankRe = /<a\b[^>]*target=["']_blank["'][^>]*>/gi;
    const alertRe = /(?<![a-zA-Z0-9_.])alert\s*\(/g;
    const tabnab = [];
    const alerts = [];
    for (const file of walk(path.join(process.cwd(), 'templates'))) {
        const relPath = path.relative(process.cwd(), file);
        const text = fs.readFileSync(file, 'utf8');
        for (const m of text.matchAll(blankRe)) {
            if (!/noopener/i.test(m[0])) tabnab.push(relPath);
        }
        if (alertRe.test(text)) alerts.push(relPath);
    }
    assert.deepStrictEqual(tabnab, [], `target=_blank missing rel=noopener: ${tabnab.join(', ')}`);
    assert.deepStrictEqual(alerts, [], `Raw alert() found in templates: ${alerts.join(', ')}`);
});

function productionForm(fetch) {
    const template = fs.readFileSync('templates/production_new.html', 'utf8');
    const script = template.slice(template.indexOf('const ingredientRows ='), template.lastIndexOf('</script>'));
    const controls = {};
    const document = {
        getElementById(id) {
            return controls[id] ??= {
                style: {}, value: '', options: [], selectedOptions: [], children: [],
                addEventListener() {},
                appendChild(row) { this.children.push(row); },
                replaceChildren(...rows) { this.children = rows; }
            };
        },
        createElement() {
            const fields = {};
            return {
                querySelectorAll: () => [],
                querySelector(selector) {
                    return fields[selector] ??= {
                        value: selector === '.material-select' ? '1' : '',
                        style: {}, setCustomValidity(message) { this.error = message; }
                    };
                }
            };
        }
    };
    const init = new Function('document', 'RAW_MATERIALS', 'SAVED_RECIPES', 'fetch', 'console',
        script + '\nreturn {updateRecipeSummary, addIngredient, loadRecipe};');
    const methods = init(document, [{id: 1, stock_qty: 10, unit: 'kg'}], [], fetch, {warn() {}});
    return {...methods, controls};
}

test('Production combines repeated materials and compares decimal quantities exactly', () => {
    const form = productionForm();
    form.addIngredient();
    const {ingredientRows, outputQty, recipeStatus} = form.controls;
    const inputs = ingredientRows.children.map(row => row.querySelector('.qty-input'));
    outputQty.value = '0.30';
    inputs[0].value = '0.1';
    inputs[1].value = '0.2';
    form.updateRecipeSummary();
    assert.equal(recipeStatus.textContent, 'Recette équilibrée');
    inputs.forEach(input => { input.value = '6'; });
    form.updateRecipeSummary();
    assert.ok(inputs.every(input => input.error));
    assert.equal(ingredientRows.children[0].querySelector('.stock-left').value, '-2 kg');
    ingredientRows.children.pop();
    form.updateRecipeSummary();
    assert.equal(inputs[0].error, '');
});

test('Production ignores superseded responses and retains rows on failure', async () => {
    const pending = {};
    const form = productionForm(url => new Promise(resolve => { pending[url.split('/').pop()] = resolve; }));
    const {finishedProduct, savedRecipe, recipeName, btnSubmit, recipeNotice, ingredientRows} = form.controls;
    const response = name => ({ok: true, json: async () => ({success: true,
        data: {name, finished_product_id: 1, items: [{raw_material_id: 1, quantity: 1}]}})});
    finishedProduct.value = '1';
    savedRecipe.value = '1';
    const first = form.loadRecipe('1');
    savedRecipe.value = '2';
    const second = form.loadRecipe('2');
    assert.equal(btnSubmit.disabled, true);
    pending[2](response('B'));
    await second;
    pending[1](response('A'));
    await first;
    assert.equal(recipeName.value, 'B');
    const row = ingredientRows.children[0];
    savedRecipe.value = '3';
    const failed = form.loadRecipe('3');
    pending[3]({ok: false, status: 500});
    await failed;
    assert.equal(btnSubmit.disabled, false);
    assert.match(recipeNotice.textContent, /indisponible/);
    assert.equal(ingredientRows.children[0], row);
});


