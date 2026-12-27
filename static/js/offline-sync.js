// FABOuanes — Gestionnaire de synchronisation hors-ligne
// Tourne dans la page (pas dans le Service Worker)

import {
  getOperationsByStatus,
  getConflictOperations,
  updateOperationStatus,
  countPending,
  countConflicts,
  cacheRefData,
} from './offline-db.js';

const SYNC_ENDPOINT = '/api/mobile/v1/offline/sync';
const BULK_SYNC_ENDPOINT = '/api/mobile/v1/offline/sync/bulk';
const MAX_SYNC_RETRIES = 3;
const REF_PAGE_SIZE = 100;
const CONFLICT_STATUS_CODES = new Set([400, 401, 403, 409, 422]);

/** Met à jour le badge dans la navbar (desktop et mobile) */
async function updatePendingBadge() {
  const count = await countPending();
  const conflictCount = await countConflicts();
  const badges = document.querySelectorAll('#offline-pending-badge, .offline-pending-badge, #mobile-offline-pending-badge');
  badges.forEach(badge => {
    const total = count + conflictCount;
    badge.textContent = total > 0 ? String(total) : '';
    badge.hidden = total === 0;
    if (conflictCount > 0) {
      badge.classList.remove('bg-warning');
      badge.classList.add('bg-danger');
      badge.setAttribute('title', `${count} en attente, ${conflictCount} en conflit`);
    } else {
      badge.classList.remove('bg-danger');
      badge.classList.add('bg-warning');
      badge.removeAttribute('title');
    }
  });
  await updateNetworkPillUI();
}

/** Met à jour la pilule réseau interactive dans la navbar */
export async function updateNetworkPillUI() {
  const pill = document.getElementById('navNetworkStatus');
  if (!pill) return;
  const dot = document.getElementById('networkPillDot');
  const icon = document.getElementById('networkPillIcon');
  const label = document.getElementById('networkPillLabel');

  const online = navigator.onLine;
  let count = 0;
  let conflicts = 0;
  try {
    count = await countPending();
    conflicts = await countConflicts();
  } catch (e) {}

  // Ne pas écraser l'affichage si une synchronisation manuelle est active
  if (pill.classList.contains('is-syncing')) return;

  pill.classList.remove('is-offline', 'is-pending', 'is-online', 'is-success', 'is-conflict');

  if (!online) {
    pill.classList.add('is-offline');
    if (dot) dot.classList.add('d-none');
    if (icon) {
      icon.className = 'bi bi-wifi-off network-pill-icon';
      icon.classList.remove('d-none', 'spinning');
    }
    const total = count + conflicts;
    if (label) label.textContent = total > 0 ? `${total} (Hors-ligne)` : 'Hors-ligne';
    pill.setAttribute('title', `Mode hors-ligne${total > 0 ? ` — ${total} opération(s) locale(s)` : ''}`);
    return;
  }

  if (conflicts > 0) {
    pill.classList.add('is-conflict');
    if (dot) dot.classList.add('d-none');
    if (icon) {
      icon.className = 'bi bi-exclamation-triangle-fill network-pill-icon text-danger';
      icon.classList.remove('d-none', 'spinning');
    }
    if (label) label.textContent = `${conflicts} conflit(s)`;
    pill.setAttribute('title', `${conflicts} conflit(s) hors-ligne requérant votre attention — Cliquer pour examiner`);
    return;
  }

  if (count > 0) {
    pill.classList.add('is-pending');
    if (dot) dot.classList.add('d-none');
    if (icon) {
      icon.className = 'bi bi-arrow-repeat network-pill-icon';
      icon.classList.remove('d-none', 'spinning');
    }
    if (label) label.textContent = `${count} en attente`;
    pill.setAttribute('title', `${count} opération(s) en attente — Cliquer pour synchroniser`);
    return;
  }

  // En ligne et synchronisé
  pill.classList.add('is-online');
  if (dot) dot.classList.remove('d-none');
  if (icon) icon.classList.add('d-none');
  if (label) label.textContent = 'En ligne';
  pill.setAttribute('title', 'Connecté au réseau — Données synchronisées');
}

const syncRequests = new Map();
let syncTail = Promise.resolve();

function scheduleSync(key, run) {
  if (syncRequests.has(key)) return syncRequests.get(key);
  const task = syncTail.then(run, run).finally(() => syncRequests.delete(key));
  syncRequests.set(key, task);
  syncTail = task;
  return task;
}

/** Synchronise toutes les opérations en attente avec verrou anti-concurrence et isolation Dead-Letter Queue */
export async function syncPendingOperations() {
  if (!navigator.onLine) return { synced: 0, failed: 0, conflicts: 0 };
  return scheduleSync('pending', _doSyncPendingOperations);
}

async function _doSyncPendingOperations() {
  const pending = await getOperationsByStatus('pending');
  if (pending.length === 0) return { synced: 0, failed: 0, conflicts: 0 };

  let synced = 0;
  let failed = 0;
  let conflicts = 0;

  for (const op of pending) {
    try {
      const mutationId = op.mutation_id || op.uuid || `fab-op-${op.id}`;
      const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || '';
      const payloadWithId = {
        ...(op.payload || {}),
        mutation_id: mutationId,
      };

      const res = await fetch(SYNC_ENDPOINT, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrfToken,
          'X-Idempotency-Key': mutationId,
        },
        body: JSON.stringify({
          mutation_id: mutationId,
          type: op.type,
          payload: payloadWithId,
        }),
      });

      if (res.ok) {
        const receipt = await res.json();
        if (res.status === 202 || receipt.ok !== true || receipt.mutation_id !== mutationId) {
          throw new Error('Confirmation de synchronisation manquante ou incorrecte.');
        }
        await updateOperationStatus(op.id, 'synced');
        synced++;
      } else {
        const rawText = await res.text();
        let reason = rawText;
        let isConflict = CONFLICT_STATUS_CODES.has(res.status);

        try {
          const json = JSON.parse(rawText);
          if (json.status === 'conflict') isConflict = true;
          reason = json.reason || json.error || json.detail || rawText;
        } catch (_) {}

        if (isConflict) {
          // Dead-Letter Queue : marque en 'conflict' dans IndexedDB sans bloquer les suivantes (inclut 401/403)
          await updateOperationStatus(op.id, 'conflict', reason);
          conflicts++;
        } else {
          const nextRetry = (op.retry_count || 0) + 1;
          await updateOperationStatus(op.id, nextRetry >= MAX_SYNC_RETRIES ? 'failed' : 'pending', reason, true);
          failed++;
        }
      }
    } catch (e) {
      const nextRetry = (op.retry_count || 0) + 1;
      await updateOperationStatus(op.id, nextRetry >= MAX_SYNC_RETRIES ? 'failed' : 'pending', e.message, true);
      failed++;
    }
  }

  await updatePendingBadge();

  if (synced > 0) showSyncToast(`${synced} opération(s) synchronisée(s) ✓`);
  if (conflicts > 0) showSyncToast(`${conflicts} opération(s) en conflit (à vérifier)`, 'danger');
  if (failed > 0) showSyncToast(`${failed} opération(s) en échec réseau`, 'warning');

  return { synced, failed, conflicts };
}

/** Synchronise un lot d'opérations via le endpoint bulk avec isolation DLQ */
export async function syncOperationsBulk(operations) {
  if (!navigator.onLine || !operations || operations.length === 0) {
    return { results: [] };
  }
  const batch = operations.slice();
  const key = JSON.stringify(batch.map(op => op.mutation_id || op.uuid || op.id));
  return scheduleSync(key, () => _doSyncOperationsBulk(batch));
}

async function _doSyncOperationsBulk(operations) {
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const opsPayload = operations.map(op => ({
    mutation_id: op.mutation_id || op.uuid,
    idempotency_key: op.mutation_id || op.uuid,
    type: op.type,
    payload: {
      ...(op.payload || {}),
      mutation_id: op.mutation_id || op.uuid,
    },
  }));

  try {
    const res = await fetch(BULK_SYNC_ENDPOINT, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
      },
      body: JSON.stringify({ operations: opsPayload }),
    });

    if (!res.ok) {
      const errorText = await res.text();
      let reason = errorText || `HTTP ${res.status}`;
      try {
        const errJson = JSON.parse(errorText);
        reason = errJson.reason || errJson.error || errJson.detail || reason;
      } catch (_) {}

      const isConflict = CONFLICT_STATUS_CODES.has(res.status);
      for (const op of operations) {
        if (isConflict) {
          await updateOperationStatus(op.id, 'conflict', reason);
        } else {
          const nextRetry = (op.retry_count || 0) + 1;
          await updateOperationStatus(op.id, nextRetry >= MAX_SYNC_RETRIES ? 'failed' : 'pending', reason, true);
        }
      }
      await updatePendingBadge();
      showSyncToast(`Échec de la synchronisation groupée (${res.status})`, 'danger');
      throw new Error(`Bulk sync failed (${res.status}): ${reason}`);
    }

    const data = await res.json();
    const receipts = new Map();
    for (const result of data.results || []) {
      const identifier = result.mutation_id;
      if (identifier) receipts.set(identifier, receipts.has(identifier) ? null : result);
    }

    for (const op of operations) {
      const match = receipts.get(op.mutation_id || op.uuid);
      if (!match) continue;

      const statusCode = Number(match.status_code || 0);
      if (match.status === 'staged' || statusCode === 202) continue;
      if (match.status === 'conflict' || CONFLICT_STATUS_CODES.has(statusCode)) {
        const reason = match.error || match.response?.reason || 'Conflit de validation';
        await updateOperationStatus(op.id, 'conflict', reason);
      } else if (match.status === 'synced' && statusCode >= 200 && statusCode < 300) {
        await updateOperationStatus(op.id, 'synced');
      } else if (statusCode === 429 || statusCode >= 500 || statusCode === 0) {
        const nextRetry = (op.retry_count || 0) + 1;
        await updateOperationStatus(
          op.id,
          nextRetry >= MAX_SYNC_RETRIES ? 'failed' : 'pending',
          match.error || `HTTP ${statusCode || 'erreur'}`,
          true
        );
      } else {
        const reason = match.error || match.response?.reason || `Statut inattendu (${statusCode})`;
        await updateOperationStatus(op.id, 'conflict', reason);
      }
    }

    await updatePendingBadge();
    return data;
  } catch (err) {
    console.error('Erreur lors du bulk sync :', err);
    throw err;
  }
}

async function fetchAllPages(endpoint, opts) {
  const all = [];
  let page = 1;
  while (true) {
    const res = await fetch(`${endpoint}?page_size=${REF_PAGE_SIZE}&page=${page}`, opts);
    if (res.status === 401 || res.status === 403) {
      return { authError: true, ok: false, items: [] };
    }
    if (!res.ok) {
      return { authError: false, ok: false, items: all };
    }
    const body = await res.json();
    const items = Array.isArray(body.data) ? body.data : (Array.isArray(body) ? body : []);
    all.push(...items);
    const meta = body.meta || {};
    const returned = typeof meta.returned === 'number' ? meta.returned : items.length;
    const total = typeof meta.total === 'number' ? meta.total : null;
    if (returned < REF_PAGE_SIZE || (total !== null && all.length >= total)) {
      break;
    }
    page++;
  }
  return { authError: false, ok: true, items: all };
}

/** Met en cache les données de référence (clients, catalogue) si un contexte Bearer API explicite est fourni */
export async function cacheReferenceData(options = {}) {
  if (!navigator.onLine) return { skipped: true, reason: 'offline' };
  // Ne pas tenter de mettre en cache si l'utilisateur n'est pas connecté (évite les erreurs 401 dans la console)
  if (typeof document !== 'undefined' && document.body && document.body.classList.contains('auth-page')) {
    return { skipped: true, reason: 'auth-page' };
  }
  const authHeader = options && typeof options.authorization === 'string' ? options.authorization.trim() : '';
  if (!/^bearer\s+\S+/i.test(authHeader)) {
    return { skipped: true, reason: 'no-bearer-token' };
  }
  try {
    const opts = { credentials: 'include', headers: { Authorization: authHeader } };
    const [clientsRes, catalogRes, suppliersRes, rawMaterialsRes] = await Promise.all([
      fetchAllPages('/api/v1/clients', opts),
      fetch('/api/v1/sellable-items', opts),
      fetchAllPages('/api/v1/suppliers', opts),
      fetchAllPages('/api/v1/raw-materials', opts),
    ]);
    // Silently abort if not authenticated (user not logged in yet)
    if (
      clientsRes.authError ||
      suppliersRes.authError ||
      rawMaterialsRes.authError ||
      catalogRes.status === 401 ||
      catalogRes.status === 403
    ) return;

    if (clientsRes.ok) {
      await cacheRefData('clients', clientsRes.items);
    }
    if (catalogRes.ok) {
      const data = await catalogRes.json();
      await cacheRefData('catalog', data.data || data);
    }
    if (suppliersRes.ok) {
      await cacheRefData('suppliers', suppliersRes.items);
    }
    if (rawMaterialsRes.ok) {
      await cacheRefData('raw_materials', rawMaterialsRes.items);
    }
  } catch (e) {
    console.warn('[FAB offline] Impossible de mettre en cache les données de référence :', e);
  }
}

function showSyncToast(message, type = 'success') {
  const toast = document.createElement('div');
  toast.className = `alert alert-${type} position-fixed bottom-0 end-0 m-3`;
  toast.style.cssText = 'z-index:9999;font-size:13px;max-width:320px;pointer-events:none';
  toast.textContent = message;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 4000);
}

/** Initialise la synchronisation et les listeners réseau */
export function initOfflineSync() {
  updatePendingBadge();
  updateNetworkPillUI();
  cacheReferenceData();

  window.syncPendingOperations = syncPendingOperations;
  window.updateNetworkPillUI = updateNetworkPillUI;

  // Clic interactif sur la pilule de statut
  const pill = document.getElementById('navNetworkStatus');
  if (pill && !pill.dataset.bound) {
    pill.dataset.bound = '1';
    pill.addEventListener('click', async (e) => {
      e.preventDefault();
      if (pill.classList.contains('is-syncing')) return;

      if (!navigator.onLine) {
        showSyncToast('Connexion internet requise pour synchroniser.', 'warning');
        if (navigator.vibrate) navigator.vibrate(30);
        return;
      }

      const dot = document.getElementById('networkPillDot');
      const icon = document.getElementById('networkPillIcon');
      const label = document.getElementById('networkPillLabel');

      pill.classList.add('is-syncing');
      if (dot) dot.classList.add('d-none');
      if (icon) {
        icon.className = 'bi bi-arrow-repeat network-pill-icon spinning';
        icon.classList.remove('d-none');
      }
      if (label) label.textContent = 'Synchronisation…';
      pill.setAttribute('title', 'Synchronisation en cours…');

      const res = await syncPendingOperations();

      pill.classList.remove('is-syncing');
      if (res.failed === 0 && res.conflicts === 0 && await countConflicts() === 0 && await countPending() === 0) {
        pill.classList.add('is-success');
        if (icon) {
          icon.className = 'bi bi-check2 network-pill-icon';
          icon.classList.remove('d-none', 'spinning');
        }
        if (label) label.textContent = res.synced > 0 ? 'Synchronisé !' : 'À jour ✓';
        pill.setAttribute('title', 'Toutes les données sont synchronisées');
        setTimeout(() => {
          updateNetworkPillUI();
        }, 2200);
      } else {
        await updateNetworkPillUI();
      }
    });
  }

  window.addEventListener('online', async () => {
    updateNetworkPillUI();
    showSyncToast('Connexion rétablie — synchronisation en cours…', 'info');
    await syncPendingOperations();
    await cacheReferenceData();
    updateNetworkPillUI();
  });

  window.addEventListener('offline', () => {
    updateNetworkPillUI();
  });

  // Sync périodique toutes les 2 minutes si en ligne
  setInterval(async () => {
    if (navigator.onLine) {
      await syncPendingOperations();
      updateNetworkPillUI();
    }
  }, 120_000);
}

