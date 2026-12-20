// dashboard-fonts.js — Corporate Typography & Brand Palette System
// Lightweight, offline-first typography enhancer for FABOuanes executive branding
(function () {
  'use strict';

  const EXECUTIVE_FONTS = [
    {
      id: 1,
      name: "Plus Jakarta Sans",
      query: "Plus+Jakarta+Sans",
      stack: "'Plus Jakarta Sans', system-ui, -apple-system, sans-serif",
      weight: "800",
      spacing: "0.02em"
    },
    {
      id: 2,
      name: "Editorial Serif",
      query: "Georgia",
      stack: "Georgia, 'Times New Roman', serif",
      weight: "700",
      spacing: "0.04em"
    },
    {
      id: 3,
      name: "Tech Mono",
      query: "Consolas",
      stack: "Consolas, 'Courier New', ui-monospace, monospace",
      weight: "700",
      spacing: "0.06em"
    },
    {
      id: 4,
      name: "Display Bold",
      query: "Impact",
      stack: "'Trebuchet MS', Impact, 'Arial Black', sans-serif",
      weight: "900",
      spacing: "0.05em"
    },
    {
      id: 5,
      name: "Classic Cursive",
      query: "SegoePrint",
      stack: "'Segoe Print', 'Brush Script MT', 'Comic Sans MS', cursive",
      weight: "700",
      spacing: "0.03em"
    },
    {
      id: 6,
      name: "System Executive",
      query: "system",
      stack: "system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
      weight: "800",
      spacing: "0.01em"
    }
  ];

  const BRAND_ACCENTS = [
    '#007AFF', // Sequoia Blue
    '#25D366', // Emerald Success
    '#E11D48', // Crimson Rose
    '#5856D6', // Royal Indigo
    '#AF52DE', // Elegant Purple
    '#FF9500'  // Warm Amber
  ];

  let currentFontIdx = 0;
  let currentColorIdx = 0;

  function applyFontObj(fontObj, index, isInitial) {
    if (!fontObj) return;
    const targets = document.querySelectorAll('.fab-logo-text-main, .nav-brand-title');
    targets.forEach(el => {
      el.style.setProperty('font-family', fontObj.stack, 'important');
      if (fontObj.weight) el.style.setProperty('font-weight', fontObj.weight, 'important');
      if (fontObj.spacing) el.style.setProperty('letter-spacing', fontObj.spacing, 'important');
    });

    try {
      localStorage.setItem('fab_active_font_query', fontObj.query);
      localStorage.setItem('fab_active_font_stack', fontObj.stack);
      localStorage.setItem('fab_active_font_name', fontObj.name);
    } catch (e) {}

    if (!isInitial && typeof window.showToast === 'function') {
      window.showToast(`Typographie : ${fontObj.name}`, 'info');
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

  function rotateFont() {
    currentFontIdx = (currentFontIdx + 1) % EXECUTIVE_FONTS.length;
    applyFontObj(EXECUTIVE_FONTS[currentFontIdx], currentFontIdx, false);
  }

  function rotateColor() {
    currentColorIdx = (currentColorIdx + 1) % BRAND_ACCENTS.length;
    applyColor(BRAND_ACCENTS[currentColorIdx]);
  }

  function restoreSavedFontAndColor() {
    try {
      const savedQuery = localStorage.getItem('fab_active_font_query');
      if (savedQuery) {
        const found = EXECUTIVE_FONTS.findIndex(f => f.query === savedQuery || f.name === savedQuery);
        if (found !== -1) {
          currentFontIdx = found;
          applyFontObj(EXECUTIVE_FONTS[found], found, true);
        }
      }
      const savedColor = localStorage.getItem('fab_active_color');
      if (savedColor && BRAND_ACCENTS.includes(savedColor)) {
        currentColorIdx = BRAND_ACCENTS.indexOf(savedColor);
        applyColor(savedColor);
      }
    } catch (e) {}
  }

  function init() {
    // Capture-phase delegation on FAB text prevents parent <a class="nav-brand"> navigation
    // while keeping the shield logo clickable to return home.
    document.querySelectorAll('.nav-brand-title, .nav-brand-text, .fab-logo-text-main').forEach(el => {
      el.style.cursor = 'pointer';
      el.style.pointerEvents = 'auto';
      el.setAttribute('title', 'Cliquer sur FAB pour changer la police et la couleur');
    });

    if (!window._fabFontClickBound) {
      window._fabFontClickBound = true;
      document.addEventListener('click', (e) => {
        const hit = e.target.closest('.nav-brand-title, .nav-brand-text, .fab-logo-text-main');
        if (!hit) return;
        e.preventDefault();
        e.stopPropagation();
        if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
        rotateFont();
        rotateColor();
      }, true);
    }

    restoreSavedFontAndColor();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
