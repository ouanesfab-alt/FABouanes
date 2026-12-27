// FABouanes official GitHub update checker & updater UI module

const STORAGE_KEY = 'fab_update_status_v1';
const CACHE_TTL_MS = 5 * 60 * 1000;

export function escapeHTML(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function readCachedStatus() {
  try {
    const raw = globalThis.sessionStorage?.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed.ts !== 'number' || (Date.now() - parsed.ts) > CACHE_TTL_MS) return null;
    return parsed.data || null;
  } catch (_) {
    return null;
  }
}

function writeCachedStatus(data) {
  try {
    globalThis.sessionStorage?.setItem(STORAGE_KEY, JSON.stringify({ ts: Date.now(), data }));
  } catch (_) {
    // Ignore storage quota errors
  }
}

function clearCachedStatus() {
  try {
    globalThis.sessionStorage?.removeItem(STORAGE_KEY);
  } catch (_) {
    // Ignore storage errors
  }
}

export function applyUpdateDots(available) {
  const show = Boolean(available);
  ['userMenuUpdateDot', 'navUpdateDot', 'drawerUpdateDot'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.hidden = !show;
  });
}

export function initUpdatesModule(config = {}) {
  const csrfToken = String(config.csrfToken || '');
  const $ = (id) => document.getElementById(id);

  const modalEl = $('updatesModal');
  const statusEl = $('updatesStatusAlert');
  const statusTextEl = $('updatesStatusText');
  const progressEl = $('updatesProgress');
  const lastCheckedEl = $('updatesLastChecked');
  const curEl = $('updatesCurrentVersion');
  const remEl = $('updatesRemoteVersion');
  const pendingWrap = $('updatesPendingWrap');
  const pendingCountEl = $('updatesPendingCount');
  const pendingList = $('updatesPendingList');
  const checkBtn = $('updatesCheckBtn');
  const checkIcon = $('updatesCheckIcon');
  const applyBtn = $('updatesApplyBtn');
  const reloadBtn = $('updatesReloadBtn');

  let lastStatus = null;
  let isBusy = false;

  const setProgress = (state = 'idle') => {
    if (!progressEl) return;
    progressEl.hidden = state === 'hidden';
    progressEl.className = 'updates-progress';
    if (state === 'busy') progressEl.classList.add('is-indeterminate');
    else if (state === 'done') progressEl.classList.add('is-complete');
  };

  const setBusyIcon = (busy) => {
    if (!checkIcon?.classList) return;
    if (busy) checkIcon.classList.add('is-spinning');
    else checkIcon.classList.remove('is-spinning');
  };

  const formatCommitRow = (line) => {
    const raw = String(line || '').trim();
    const match = /^([0-9a-f]{6,12})\s+(.+)$/i.exec(raw);
    if (!match) {
      return `<li class="updates-commit-item"><span class="updates-commit-msg">${escapeHTML(raw)}</span></li>`;
    }
    return `<li class="updates-commit-item"><span class="updates-commit-sha">${escapeHTML(match[1])}</span> <span class="updates-commit-msg">${escapeHTML(match[2])}</span></li>`;
  };

  const setAlert = (msg, variant = 'secondary') => {
    if (!statusEl) return;
    const stateMap = {
      primary: 'is-available',
      info: 'is-applying',
      success: 'is-uptodate',
      warning: 'is-warning',
      danger: 'is-error',
      secondary: 'is-checking',
    };
    const stateClass = stateMap[variant] || 'is-checking';
    statusEl.className = `updates-status-box alert-${variant} ${stateClass}`;
    if (statusTextEl) statusTextEl.textContent = msg;
    else statusEl.textContent = msg;
  };

  const stampChecked = (data) => {
    if (!lastCheckedEl) return;
    const ts = Number(data?.checked_at || 0);
    if (!ts) return;
    const ageSec = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (ageSec < 60) lastCheckedEl.textContent = 'Vérifié à l’instant';
    else lastCheckedEl.textContent = `Vérifié il y a ${Math.round(ageSec / 60)} min`;
  };

  const renderStatus = (data) => {
    lastStatus = data;
    const hasUpdate = Boolean(data?.update_available);
    applyUpdateDots(hasUpdate);
    stampChecked(data);

    if (curEl) {
      const bits = [data?.app_version ? `v${data.app_version}` : '', data?.local_sha || '', data?.branch ? `(${data.branch})` : ''].filter(Boolean);
      curEl.textContent = bits.join(' ') || '—';
    }
    if (remEl) {
      const bits = [data?.remote_sha || '', data?.commits_behind > 0 ? `(+${data.commits_behind})` : ''].filter(Boolean);
      remEl.textContent = bits.join(' ') || '—';
    }
    if (pendingWrap && pendingList) {
      const items = Array.isArray(data?.pending_commits) ? data.pending_commits : [];
      pendingWrap.hidden = items.length === 0;
      if (pendingCountEl) pendingCountEl.textContent = items.length === 1 ? '1 commit' : `${items.length} commits`;
      pendingList.innerHTML = items.map(formatCommitRow).join('');
    }
    if (applyBtn) {
      applyBtn.hidden = !(hasUpdate && Boolean(data?.can_apply));
      applyBtn.disabled = false;
    }
    if (reloadBtn) reloadBtn.hidden = true;

    if (data?.error) {
      setProgress('hidden');
      setAlert(data.message || data.error, 'danger');
    } else if (hasUpdate && data?.can_apply) {
      setProgress('hidden');
      setAlert(data.message || 'Une mise à jour est disponible.', 'primary');
    } else if (hasUpdate) {
      setProgress('hidden');
      setAlert(data.message || 'Mise à jour détectée (action manuelle requise).', 'warning');
    } else {
      setProgress('done');
      setAlert(data?.message || 'Votre application FABouanes est à jour.', 'success');
    }
  };

  const openModal = () => {
    if (!modalEl) return;
    if (globalThis.bootstrap?.Modal) {
      globalThis.bootstrap.Modal.getOrCreateInstance(modalEl).show();
    } else {
      modalEl.hidden = false;
      modalEl.classList.add('show');
    }
  };

  const checkUpdates = async (force = false) => {
    if (isBusy) return null;
    if (!force) {
      const cached = readCachedStatus();
      if (cached) {
        renderStatus(cached);
        return cached;
      }
    }
    isBusy = true;
    if (checkBtn) checkBtn.disabled = true;
    setBusyIcon(true);
    if (force) {
      setProgress('busy');
      setAlert('Recherche de mises à jour sur GitHub officiel…', 'secondary');
    }
    try {
      const resp = await fetch(`/updates/api/check${force ? '?force=1' : ''}`, { credentials: 'same-origin' });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.success) {
        setProgress('hidden');
        setAlert(data.error || `Erreur lors de la vérification (HTTP ${resp.status}).`, 'danger');
        return null;
      }
      writeCachedStatus(data);
      renderStatus(data);
      return data;
    } catch (_) {
      setProgress('hidden');
      setAlert('Impossible de vérifier les mises à jour (erreur réseau).', 'danger');
      return null;
    } finally {
      isBusy = false;
      setBusyIcon(false);
      if (checkBtn) checkBtn.disabled = false;
    }
  };

  const applyUpdate = async () => {
    if (isBusy || !lastStatus?.can_apply) return null;
    isBusy = true;
    if (applyBtn) applyBtn.disabled = true;
    if (checkBtn) checkBtn.disabled = true;
    setBusyIcon(true);
    setProgress('busy');
    setAlert('Téléchargement et installation depuis GitHub officiel…', 'info');

    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    try {
      const resp = await fetch('/updates/api/apply', { method: 'POST', body: fd, credentials: 'same-origin' });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.success) {
        setProgress('hidden');
        setAlert(data.error || `Échec de la mise à jour (HTTP ${resp.status}).`, 'danger');
        return null;
      }
      clearCachedStatus();
      applyUpdateDots(false);
      if (applyBtn) applyBtn.hidden = true;
      if (reloadBtn) reloadBtn.hidden = !data.restart_required;
      if (pendingWrap) pendingWrap.hidden = true;
      if (curEl && data.after_sha) curEl.textContent = `${data.after_sha} (redémarrage requis)`;
      setProgress('done');
      setAlert(data.message || 'Mise à jour effectuée avec succès.', 'success');
      if (typeof globalThis.window?.showToast === 'function') {
        globalThis.window.showToast(data.message || 'Mise à jour terminée.', 'success');
      }
      return data;
    } catch (_) {
      setProgress('hidden');
      setAlert('Erreur réseau pendant la mise à jour.', 'danger');
      return null;
    } finally {
      isBusy = false;
      setBusyIcon(false);
      if (applyBtn) applyBtn.disabled = false;
      if (checkBtn) checkBtn.disabled = false;
    }
  };

  const handleOpenClick = () => {
    const drawerClose = $('drawerClose');
    if (drawerClose && typeof drawerClose.click === 'function') {
      const drawer = $('navDrawer');
      if (drawer && drawer.classList?.contains('open')) drawerClose.click();
    }
    openModal();
    // Show cached status immediately (macOS instant sheet feel), refresh only if stale
    checkUpdates(false);
  };

  $('navUpdatesBtn')?.addEventListener('click', handleOpenClick);
  $('drawerUpdatesBtn')?.addEventListener('click', handleOpenClick);
  checkBtn?.addEventListener('click', () => checkUpdates(true));
  applyBtn?.addEventListener('click', applyUpdate);
  reloadBtn?.addEventListener('click', () => globalThis.window?.location?.reload?.());

  // Silent non-blocking initial check for the red dot
  checkUpdates(false);

  return { checkUpdates, applyUpdate, renderStatus, openModal };
}
