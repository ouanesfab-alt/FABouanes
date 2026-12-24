const themeColors = {
  light: '#1a2235',
  dark: '#0d1117',
  windows: '#0067c0',
  'windows-dark': '#202020'
};
const fonts = { jakarta: true, arial: true, segoe: true, system: true };
const navLayouts = { horizontal: true, vertical: true };
const perfModes = { perf: true, balanced: true, luxe: true };

function readStorage(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    return value === null ? fallback : value;
  } catch (e) {
    return fallback;
  }
}

function writeStorage(key, value) {
  try { localStorage.setItem(key, value); } catch (e) {}
}

function removeStorage(key) {
  try { localStorage.removeItem(key); } catch (e) {}
}

function markSelected(selector, key, value) {
  document.querySelectorAll(selector).forEach(function (button) {
    const selected = button.dataset[key] === value;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', selected ? 'true' : 'false');
  });
}

export function applyTheme(theme, opts) {
  const name = themeColors[theme] ? theme : 'light';
  if (opts && opts.animate) document.documentElement.classList.add('theme-changing');
  document.documentElement.setAttribute('data-theme', name);
  document.documentElement.setAttribute('data-bs-theme', name.includes('dark') ? 'dark' : 'light');
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', themeColors[name]);
  markSelected('.js-theme', 'themeValue', name);
  const navIcon = document.getElementById('themeToggleIcon') || document.querySelector('#themeToggleBtnNavbar .bi');
  if (navIcon) {
    navIcon.className = 'bi ' + (name.includes('dark') ? 'bi-sun' : 'bi-moon');
  }
  window.clearTimeout(window.fabThemeTimer);
  if (opts && opts.animate) {
    window.fabThemeTimer = window.setTimeout(function () {
      document.documentElement.classList.remove('theme-changing');
    }, 280);
  }
  try {
    document.dispatchEvent(new CustomEvent('fab:theme-changed', { detail: { theme: name } }));
  } catch (e) {}
  return name;
}

export function applyFont(font, opts) {
  const name = fonts[font] ? font : 'system';
  if (opts && opts.animate) document.documentElement.classList.add('font-changing');
  document.documentElement.setAttribute('data-font', name);
  markSelected('.js-font', 'font', name);
  window.clearTimeout(window.fabFontTimer);
  if (opts && opts.animate) {
    window.fabFontTimer = window.setTimeout(function () {
      document.documentElement.classList.remove('font-changing');
    }, 280);
  }
  try {
    document.dispatchEvent(new CustomEvent('fab:font-changed', { detail: { font: name } }));
  } catch (e) {}
  return name;
}

export function navHidden() {
  return document.documentElement.getAttribute('data-nav-hidden') === '1';
}

export function updateSideNavToggle() {
  const button = document.getElementById('sideNavToggle');
  if (!button) return;
  const vertical = document.documentElement.getAttribute('data-nav') === 'vertical';
  const hidden = navHidden();
  button.hidden = !vertical;
  button.setAttribute('aria-label', hidden ? 'Afficher la barre verticale' : 'Masquer la barre verticale');
  button.setAttribute('aria-expanded', hidden ? 'false' : 'true');
  button.innerHTML = '<i class="bi bi-list"></i>';
}

export function applyNavLayout(layout) {
  const name = navLayouts[layout] ? layout : 'horizontal';
  document.documentElement.setAttribute('data-nav', name);
  markSelected('.js-nav-layout', 'navLayout', name);
  updateSideNavToggle();
  return name;
}

export function applyNavHidden(hidden) {
  const hasToggle = !!document.getElementById('sideNavToggle');
  const value = (hidden && hasToggle) ? '1' : '0';
  document.documentElement.setAttribute('data-nav-hidden', value);
  writeStorage('fab_nav_hidden', value);
  updateSideNavToggle();
  return value;
}

export function applyPerfMode(mode) {
  const name = perfModes[mode] ? mode : 'balanced';
  document.documentElement.setAttribute('data-perf', name);
  markSelected('.js-perf-mode', 'perfMode', name);
  try {
    document.dispatchEvent(new CustomEvent('fab:perf-changed', { detail: { mode: name } }));
  } catch (e) {}
  return name;
}

export function initThemeModule() {
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('mobile_shell') === '1') writeStorage('fab_mobile_shell', '1');
    if (params.get('mobile_shell') === '0') removeStorage('fab_mobile_shell');
  } catch (e) {}

  applyTheme(readStorage('fab_theme', 'light'));
  applyFont(readStorage('fab_font', 'system'));
  applyNavHidden(readStorage('fab_nav_hidden', '0') === '1');
  applyNavLayout(readStorage('fab_nav_layout', 'horizontal'));
  applyPerfMode(readStorage('fab_perf_mode', 'balanced'));

  document.addEventListener('click', function (event) {
    const navToggle = event.target.closest('#themeToggleBtnNavbar');
    if (navToggle) {
      event.preventDefault();
      const current = document.documentElement.getAttribute('data-theme') || readStorage('fab_theme', 'light');
      const next = current.includes('dark') ? 'light' : 'dark';
      const applied = applyTheme(next, { animate: true });
      writeStorage('fab_theme', applied);
      return;
    }

    const themeButton = event.target.closest('.js-theme');
    if (themeButton) {
      event.preventDefault();
      const applied = applyTheme(themeButton.dataset.themeValue, { animate: true });
      writeStorage('fab_theme', applied);
      return;
    }

    const fontButton = event.target.closest('.js-font');
    if (fontButton) {
      event.preventDefault();
      const applied = applyFont(fontButton.dataset.font, { animate: true });
      writeStorage('fab_font', applied);
      return;
    }

    const navButton = event.target.closest('.js-nav-layout');
    if (navButton) {
      event.preventDefault();
      const applied = applyNavLayout(navButton.dataset.navLayout);
      writeStorage('fab_nav_layout', applied);
      return;
    }

    const perfButton = event.target.closest('.js-perf-mode');
    if (perfButton) {
      event.preventDefault();
      const applied = applyPerfMode(perfButton.dataset.perfMode);
      writeStorage('fab_perf_mode', applied);
    }
  });

  const sideNavToggle = document.getElementById('sideNavToggle');
  if (sideNavToggle) {
    sideNavToggle.addEventListener('click', function () {
      applyNavHidden(!navHidden());
    });
  }
}
