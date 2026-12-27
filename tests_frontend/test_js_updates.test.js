import assert from 'node:assert/strict';
import test from 'node:test';

import { applyUpdateDots, escapeHTML, initUpdatesModule } from '../static/js/modules/updates.js';

test('updates.js manages red dots, cache, modal check, apply flow and error handling', async () => {
  const makeEl = (id = '') => {
    const listeners = new Map();
    const classes = new Set();
    return {
      id, hidden: true, disabled: false, textContent: '', innerHTML: '', className: '',
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
      },
      click() {},
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      dispatch(t) { return (listeners.get(t) || []).map((fn) => fn()); },
    };
  };

  const ids = [
    'updatesModal', 'updatesStatusAlert', 'updatesStatusText', 'updatesProgress',
    'updatesLastChecked', 'updatesCurrentVersion', 'updatesRemoteVersion',
    'updatesPendingWrap', 'updatesPendingCount', 'updatesPendingList',
    'updatesCheckBtn', 'updatesCheckIcon', 'updatesApplyBtn',
    'updatesReloadBtn', 'navUpdatesBtn', 'drawerUpdatesBtn', 'userMenuUpdateDot',
    'navUpdateDot', 'drawerUpdateDot', 'drawerClose', 'navDrawer',
  ];
  const elements = new Map(ids.map((id) => [id, makeEl(id)]));
  elements.get('navDrawer').classList.add('open');

  const store = new Map();
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  const prevStorage = globalThis.sessionStorage;
  const prevBs = globalThis.bootstrap;
  const toasts = [];
  let reloaded = false;
  let bsShown = 0;
  let mode = 'available';

  globalThis.document = { getElementById: (id) => elements.get(id) || null };
  globalThis.window = { showToast: (m, t) => toasts.push({ m, t }), location: { reload: () => { reloaded = true; } } };
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, v),
    removeItem: (k) => store.delete(k),
  };
  globalThis.fetch = async (url) => {
    if (mode === 'throw') throw new Error('offline');
    if (mode === 'err') return { ok: false, status: 500, json: async () => ({ success: false, error: 'Boom' }) };
    if (url.startsWith('/updates/api/check')) {
      return {
        ok: true,
        json: async () => ({
          success: true,
          app_version: '2.3.0',
          branch: 'main',
          local_sha: '1111111',
          remote_sha: '2222222',
          commits_behind: mode === 'uptodate' ? 0 : 2,
          pending_commits: mode === 'uptodate' ? [] : ['2222222 <script>x</script>'],
          update_available: mode !== 'uptodate',
          can_apply: mode === 'available',
          message: mode === 'uptodate' ? 'À jour.' : '2 mises à jour disponibles.',
        }),
      };
    }
    return {
      ok: true,
      json: async () => ({
        success: true,
        before_sha: '1111111',
        after_sha: '2222222',
        updated_commits: 2,
        restart_required: true,
        message: 'Mise à jour terminée.',
      }),
    };
  };

  try {
    assert.equal(escapeHTML('<b>"x"</b>'), '&lt;b&gt;&quot;x&quot;&lt;/b&gt;');
    const mod = initUpdatesModule({ csrfToken: 'tok123' });
    await new Promise((r) => setTimeout(r, 15));

    // Red dots visible on user menu, navbar item & mobile drawer
    assert.equal(elements.get('userMenuUpdateDot').hidden, false);
    assert.equal(elements.get('navUpdateDot').hidden, false);
    assert.equal(elements.get('drawerUpdateDot').hidden, false);
    assert.equal(elements.get('updatesApplyBtn').hidden, false);
    assert.ok(!elements.get('updatesPendingList').innerHTML.includes('<script>'));

    // Cached check hits sessionStorage cleanly
    const cached = await mod.checkUpdates(false);
    assert.equal(cached.remote_sha, '2222222');

    // Open modal from drawer button (fallback) & nav button (Bootstrap Modal path)
    elements.get('drawerUpdatesBtn').dispatch('click');
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(elements.get('updatesModal').hidden, false);
    globalThis.bootstrap = { Modal: { getOrCreateInstance: () => ({ show: () => { bsShown += 1; } }) } };
    elements.get('navUpdatesBtn').dispatch('click');
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(bsShown, 1);

    // Apply update clears red dots, reveals Reload button, shows toast
    const applied = await mod.applyUpdate();
    assert.equal(applied.after_sha, '2222222');
    assert.equal(elements.get('userMenuUpdateDot').hidden, true);
    assert.equal(elements.get('navUpdateDot').hidden, true);
    assert.equal(elements.get('drawerUpdateDot').hidden, true);
    assert.equal(elements.get('updatesReloadBtn').hidden, false);
    elements.get('updatesReloadBtn').dispatch('click');
    assert.equal(reloaded, true);
    assert.equal(toasts.length, 1);

    // Apply error paths (HTTP 500 & network throw)
    mode = 'available';
    await mod.checkUpdates(true);
    mode = 'err';
    assert.equal(await mod.applyUpdate(), null);
    assert.ok(elements.get('updatesStatusAlert').className.includes('danger'));
    mode = 'throw';
    assert.equal(await mod.applyUpdate(), null);
    assert.ok(elements.get('updatesStatusAlert').className.includes('danger'));

    // Check button click triggers forced refresh
    mode = 'uptodate';
    elements.get('updatesCheckBtn').dispatch('click');
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(elements.get('navUpdateDot').hidden, true);
    assert.equal(elements.get('updatesApplyBtn').hidden, true);

    // Warning state (update available but cannot auto-apply)
    mode = 'readonly';
    await mod.checkUpdates(true);
    assert.equal(elements.get('navUpdateDot').hidden, false);
    assert.equal(elements.get('updatesApplyBtn').hidden, true);
    assert.ok(elements.get('updatesStatusAlert').className.includes('warning'));

    // Non-SHA commit row, single-commit count & checked_at timestamps
    mod.renderStatus({
      update_available: true,
      can_apply: true,
      pending_commits: ['Note sans SHA'],
      checked_at: Math.floor(Date.now() / 1000) - 5,
    });
    assert.equal(elements.get('updatesPendingCount').textContent, '1 commit');
    assert.ok(elements.get('updatesLastChecked').textContent.includes('instant'));
    mod.renderStatus({
      update_available: false,
      pending_commits: [],
      checked_at: Math.floor(Date.now() / 1000) - 180,
    });
    assert.ok(elements.get('updatesLastChecked').textContent.includes('3 min'));

    // HTTP & network error paths on checkUpdates + throwing sessionStorage guards
    globalThis.sessionStorage = {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('quota'); },
      removeItem: () => { throw new Error('blocked'); },
    };
    mode = 'available';
    assert.equal((await mod.checkUpdates(false)).remote_sha, '2222222');
    assert.equal((await mod.applyUpdate()).after_sha, '2222222');
    mode = 'err';
    assert.equal(await mod.checkUpdates(false), null);
    mode = 'throw';
    assert.equal(await mod.checkUpdates(true), null);
    mod.renderStatus({ update_available: false, error: 'Git absent', message: 'Git absent' });
    assert.ok(elements.get('updatesStatusAlert').className.includes('danger'));
    applyUpdateDots(false);
    assert.equal(elements.get('navUpdateDot').hidden, true);

    // Fallback when updatesStatusText is absent
    elements.delete('updatesStatusText');
    const modNoText = initUpdatesModule({ csrfToken: 'tok123' });
    modNoText.renderStatus({ update_available: false, message: 'OK fallback' });
    assert.equal(elements.get('updatesStatusAlert').textContent, 'OK fallback');
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
    globalThis.sessionStorage = prevStorage;
    globalThis.bootstrap = prevBs;
  }
});
