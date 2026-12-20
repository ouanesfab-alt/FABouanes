// dashboard-fonts.js — 300 Fonts & 300 Colors Rotation System (Offline-first, CSP-safe)
// Loads full 300-font / 300-color palette from /static/js/data/clock-data.json
// and applies it to FAB (.nav-brand-title) and fabouanes (.fab-logo-text-main).
(function () {
  'use strict';

  const PALETTE_URL = '/static/js/data/clock-data.json?v=20261220-300';

  // Instant built-in fallback before JSON loads (kept compact for < 10 KB budget)
  const EXECUTIVE_FONTS = [
    { name: "Plus Jakarta Sans", stack: "'Plus Jakarta Sans', system-ui, -apple-system, sans-serif" },
    { name: "Editorial Serif", stack: "Georgia, 'Times New Roman', serif" },
    { name: "Tech Mono", stack: "Consolas, 'Courier New', ui-monospace, monospace" },
    { name: "Display Bold", stack: "Impact, 'Arial Black', sans-serif" },
    { name: "Classic Cursive", stack: "'Segoe Print', 'Brush Script MT', cursive" },
    { name: "System Executive", stack: "system-ui, -apple-system, 'Segoe UI', sans-serif" }
  ];

  const BRAND_ACCENTS = [
    '#007AFF', '#25D366', '#E11D48', '#5856D6', '#AF52DE', '#FF9500'
  ];

  let fontsPool = EXECUTIVE_FONTS;
  let colorsPool = BRAND_ACCENTS;
  let currentFontIdx = -1;
  let currentColorIdx = -1;
  let dataLoaded = false;

  function pickNextIndex(len, current) {
    if (len <= 1) return 0;
    let idx;
    do {
      idx = Math.floor(Math.random() * len);
    } while (idx === current);
    return idx;
  }

  function applyFontObj(fontObj, isInitial) {
    if (!fontObj || !fontObj.stack) return;
    const targets = document.querySelectorAll('.fab-logo-text-main, .nav-brand-title');
    targets.forEach(el => {
      if (isInitial) {
        el.style.setProperty('font-family', fontObj.stack, 'important');
        return;
      }
      el.style.transition = 'opacity 0.16s ease, color 0.35s ease, font-family 0.25s ease';
      el.style.opacity = '0.35';
      setTimeout(() => {
        el.style.setProperty('font-family', fontObj.stack, 'important');
        el.style.opacity = '1';
      }, 120);
    });

    try {
      localStorage.setItem('fab_active_font_name', fontObj.name || '');
      localStorage.setItem('fab_active_font_stack', fontObj.stack);
    } catch (e) {}

    if (!isInitial && typeof window.showToast === 'function' && fontObj.name) {
      window.showToast(`Police : ${fontObj.name}`, 'info');
    }
  }

  function applyColor(colorStr) {
    if (!colorStr) return;
    const targets = document.querySelectorAll('.fab-logo-text-main, .nav-brand-title, .page-title-main');
    targets.forEach(el => {
      el.style.setProperty('color', colorStr, 'important');
    });
    try {
      localStorage.setItem('fab_active_color', colorStr);
    } catch (e) {}
  }

  function rotateFont(isInitial = false) {
    currentFontIdx = pickNextIndex(fontsPool.length, currentFontIdx);
    applyFontObj(fontsPool[currentFontIdx], isInitial);
  }

  function rotateColor() {
    currentColorIdx = pickNextIndex(colorsPool.length, currentColorIdx);
    applyColor(colorsPool[currentColorIdx]);
  }

  function bindTargets() {
    document.querySelectorAll('.nav-brand-title, .nav-brand-text, .fab-logo-text-main').forEach(el => {
      el.style.cursor = 'pointer';
      el.style.pointerEvents = 'auto';
      el.setAttribute('title', `Cliquer pour changer la police et la couleur (${fontsPool.length} polices / ${colorsPool.length} couleurs)`);
    });
  }

  function restoreSavedFontAndColor() {
    try {
      const savedStack = localStorage.getItem('fab_active_font_stack');
      const savedName = localStorage.getItem('fab_active_font_name') || '';
      if (savedStack) {
        applyFontObj({ name: savedName, stack: savedStack }, true);
        const found = fontsPool.findIndex(f => f.name === savedName || f.stack === savedStack);
        if (found !== -1) currentFontIdx = found;
      }
      const savedColor = localStorage.getItem('fab_active_color');
      if (savedColor) {
        applyColor(savedColor);
        const cIdx = colorsPool.indexOf(savedColor);
        if (cIdx !== -1) currentColorIdx = cIdx;
      }
    } catch (e) {}
  }

  function loadFullPalette() {
    if (dataLoaded) return Promise.resolve();
    return fetch(PALETTE_URL)
      .then(r => (r.ok ? r.json() : null))
      .then(data => {
        if (!data) return;
        if (Array.isArray(data.fonts) && data.fonts.length > 0) {
          fontsPool = data.fonts;
        }
        if (Array.isArray(data.colors) && data.colors.length > 0) {
          colorsPool = data.colors;
        }
        dataLoaded = true;
        bindTargets();
      })
      .catch(() => {});
  }

  function init() {
    bindTargets();
    restoreSavedFontAndColor();

    if (!window._fabFontClickBound) {
      window._fabFontClickBound = true;
      document.addEventListener('click', (e) => {
        const hit = e.target.closest('.nav-brand-title, .nav-brand-text, .fab-logo-text-main');
        if (!hit) return;
        e.preventDefault();
        e.stopPropagation();
        if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
        rotateFont(false);
        rotateColor();
      }, true);
    }

    if (!window._fabFontLifecycleBound) {
      window._fabFontLifecycleBound = true;
      document.addEventListener('fab:page-loaded', () => {
        bindTargets();
        restoreSavedFontAndColor();
      });
    }

    loadFullPalette().then(() => {
      if (!window._fabFontTimersStarted) {
        window._fabFontTimersStarted = true;
        setInterval(() => rotateFont(true), 20000);
        setInterval(() => rotateColor(), 20000);
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
