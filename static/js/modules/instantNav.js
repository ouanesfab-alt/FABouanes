// FABOuanes ERP — Instant Native Hover/Focus/Idle Prefetcher & Vibrant Progress Bar

let progressBar = null;

const RANDOM_GRADIENTS = [
  {
    bg: 'linear-gradient(90deg, #ff0000, #ff7f00, #ffff00, #00ff00, #007aff, #4b0082, #8b00ff)',
    shadow: '0 0 12px rgba(255, 127, 0, 0.9), 0 0 6px rgba(0, 122, 255, 0.9)'
  },
  {
    bg: 'linear-gradient(90deg, #ff007f, #7f00ff, #00f0ff, #ff007f)',
    shadow: '0 0 12px rgba(255, 0, 127, 0.9), 0 0 6px rgba(0, 240, 255, 0.9)'
  },
  {
    bg: 'linear-gradient(90deg, #ff4500, #ff8c00, #ffd700, #ff1493)',
    shadow: '0 0 12px rgba(255, 69, 0, 0.9), 0 0 6px rgba(255, 215, 0, 0.9)'
  },
  {
    bg: 'linear-gradient(90deg, #00f2fe, #4facfe, #00ff87, #60efff)',
    shadow: '0 0 12px rgba(0, 242, 254, 0.9), 0 0 6px rgba(0, 255, 135, 0.9)'
  },
  {
    bg: 'linear-gradient(90deg, #b000ff, #e100ff, #00e5ff, #7000ff)',
    shadow: '0 0 12px rgba(176, 0, 255, 0.9), 0 0 6px rgba(0, 229, 255, 0.9)'
  },
  {
    bg: 'linear-gradient(90deg, #39ff14, #00e5ff, #007aff, #39ff14)',
    shadow: '0 0 12px rgba(57, 255, 20, 0.9), 0 0 6px rgba(0, 122, 255, 0.9)'
  }
];

function getProgressBar() {
  if (!progressBar) {
    progressBar = document.createElement('div');
    progressBar.id = 'instant-nav-bar';
    progressBar.style.cssText = 'position:fixed;top:0;left:0;right:0;height:2px;z-index:999999;transform-origin:0 50%;transform:scaleX(0);opacity:0;pointer-events:none;background:var(--accent,#2563eb);transition:transform 0.18s cubic-bezier(0.22,1,0.36,1),opacity 0.15s ease;will-change:transform,opacity;';
    document.body.appendChild(progressBar);
  }
  return progressBar;
}

export function triggerRainbowProgressBar() {
  const bar = getProgressBar();
  bar.style.opacity = '1';
  bar.style.transform = 'scaleX(0.7)';
  requestAnimationFrame(() => {
    setTimeout(() => {
      bar.style.transform = 'scaleX(1)';
      setTimeout(() => {
        bar.style.opacity = '0';
        setTimeout(() => {
          bar.style.transform = 'scaleX(0)';
        }, 160);
      }, 180);
    }, 60);
  });
}

const prefetchedUrls = new Set();

export function prefetch(url) {
  if (!url || prefetchedUrls.has(url)) return;
  if (url.startsWith('#') || url.startsWith('javascript:')) return;
  if (url.includes('/logout') || url.includes('/print/')) return;
  // Ne pas précharger de formulaires transactionnels complexes (création/édition/suppression)
  if (url.includes('/new') || url.includes('/edit') || url.includes('/create') || url.includes('/delete')) return;

  try {
    const urlObj = new URL(url, window.location.origin);
    if (urlObj.origin !== window.location.origin) return;

    prefetchedUrls.add(url);
    const link = document.createElement('link');
    link.rel = 'prefetch';
    link.href = url;
    link.as = 'document';
    document.head.appendChild(link);
  } catch (e) {}
}

export function prefetchPrimaryRoutes() {
  // Disabled automatic 9-route idle prefetch storm to keep the backend responsive under load.
  // Prefetching now runs strictly on user intent (hover/touch/focus).
}

let _prefetchHandler = null;
let _clickHandler = null;

let navAbortController = null;

export function getNavSignal() {
  if (!navAbortController) {
    navAbortController = new AbortController();
  }
  return navAbortController.signal;
}

export function abortPreviousPage() {
  if (navAbortController) {
    navAbortController.abort();
  }
  navAbortController = new AbortController();
  return navAbortController;
}

export function destroyAllCharts() {
  if (typeof window.destroyDashboardCharts === 'function') {
    try { window.destroyDashboardCharts(); } catch (e) {}
  }
  if (window.kpiChartInstance) {
    try { window.kpiChartInstance.destroy(); } catch (e) {}
    window.kpiChartInstance = null;
  }
  if (window.reportChartInstances) {
    try {
      Object.values(window.reportChartInstances).forEach(c => {
        try { c?.destroy?.(); } catch (e) {}
      });
    } catch (e) {}
    window.reportChartInstances = {};
  }
  if (window.Chart && window.Chart.instances) {
    try {
      Object.values(window.Chart.instances).forEach(c => {
        try { c?.destroy?.(); } catch (e) {}
      });
    } catch (e) {}
  }
}

export function notifyPageLoaded(detail = {}) {
  const event = new CustomEvent('fab:page-loaded', { bubbles: true, detail });
  document.dispatchEvent(event);
  window.dispatchEvent(event);
}

// Expose lifecycle hooks on window
window.getNavSignal = getNavSignal;
window.abortPreviousPage = abortPreviousPage;
window.destroyAllCharts = destroyAllCharts;
window.notifyPageLoaded = notifyPageLoaded;

export async function navigateTo(url, push = true) {
  abortPreviousPage();
  destroyAllCharts();
  triggerRainbowProgressBar();
  notifyPageLoaded({ url });

  if (push) {
    window.location.href = url;
  } else {
    window.location.replace(url);
  }
}

export function destroyInstantNavModule() {
  if (_prefetchHandler) {
    document.removeEventListener('mouseover', _prefetchHandler);
    document.removeEventListener('touchstart', _prefetchHandler);
    document.removeEventListener('focusin', _prefetchHandler);
    _prefetchHandler = null;
  }
  if (_clickHandler) {
    document.removeEventListener('click', _clickHandler);
    _clickHandler = null;
  }
  if (progressBar && progressBar.parentNode) {
    progressBar.parentNode.removeChild(progressBar);
    progressBar = null;
  }
  const rainbowStyle = document.getElementById('rainbow-nav-style');
  if (rainbowStyle && rainbowStyle.parentNode) {
    rainbowStyle.parentNode.removeChild(rainbowStyle);
  }
}

export function initInstantNavModule() {
  // Cleanup any previous handlers
  destroyInstantNavModule();

  // Prefetch ONLY on explicit user intent (debounced hover/touch/focus — zero background storm)
  let _hoverTimer = null;
  _prefetchHandler = (e) => {
    const link = e.target.closest('a');
    if (!link || !link.href) return;
    if (link.hasAttribute('data-no-instant-nav') || link.classList.contains('no-instant-nav')) return;
    if (document.querySelector('form[data-dirty="true"], form.transactional-dirty')) return;
    if (e.type === 'mouseover') {
      clearTimeout(_hoverTimer);
      const href = link.href;
      _hoverTimer = setTimeout(() => prefetch(href), 90);
    } else {
      prefetch(link.href);
    }
  };

  document.addEventListener('mouseover', _prefetchHandler, { passive: true });
  document.addEventListener('touchstart', _prefetchHandler, { passive: true });
  document.addEventListener('focusin', _prefetchHandler, { passive: true });

  _clickHandler = (e) => {
    const link = e.target.closest('a');
    if (!link) return;
    if (link.hasAttribute('data-no-instant-nav') || link.classList.contains('no-instant-nav') || link.classList.contains('js-no-transition')) return;

    const href = link.getAttribute('href');
    if (!href || href.startsWith('#') || href.startsWith('javascript:')) return;
    if (link.target === '_blank' || link.hasAttribute('download')) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;

    try {
      const urlObj = new URL(link.href, window.location.origin);
      if (urlObj.origin === window.location.origin) {
        if (urlObj.pathname.startsWith('/print/') || urlObj.pathname.includes('/logout')) return;
        triggerRainbowProgressBar();
        abortPreviousPage();
        destroyAllCharts();
      }
    } catch (err) {}
  };

  document.addEventListener('click', _clickHandler);

  // Expose hook globally for SPA or custom cleanup
  window.destroyInstantNav = destroyInstantNavModule;
}


