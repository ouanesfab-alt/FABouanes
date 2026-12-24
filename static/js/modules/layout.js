import { absoluteUrl } from './api.js';

export function openInvoice(event, url) {
  if (event) {
    try { event.preventDefault(); } catch (e) {}
  }
  let dest = url || (event && (event.currentTarget || event.target) && ((event.currentTarget && event.currentTarget.href) || (event.target && event.target.closest('a') && event.target.closest('a').href)));
  if (!dest || dest === '#' || dest === window.location.href + '#' || dest.indexOf('javascript:') === 0) return;
  if (dest.indexOf('/') === 0) dest = window.location.protocol + '//' + window.location.host + dest;
  window.location.href = dest;
}

export function initLayoutModule() {
  document.querySelectorAll('[data-fab-switch-root]').forEach(function (root) {
    const buttons = Array.from(root.querySelectorAll('[data-fab-switch-target]'));
    const panels = buttons.map(function (btn) { return document.getElementById(btn.getAttribute('data-fab-switch-target')); }).filter(Boolean);
    const placeholder = document.getElementById(root.getAttribute('data-fab-switch-placeholder') || '');
    const storageKey = root.id === 'dashboardSwitchButtons' ? 'fab_dash_tab' : (root.id ? 'fab_switch_' + root.id : null);

    function reset(showPlaceholder) {
      buttons.forEach(function (btn) { btn.classList.remove('is-active'); btn.setAttribute('aria-pressed', 'false'); });
      panels.forEach(function (panel) { panel.hidden = true; });
      if (placeholder) placeholder.hidden = !showPlaceholder;
    }

    buttons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        const target = btn.getAttribute('data-fab-switch-target');
        const panel = document.getElementById(target);
        const active = btn.classList.contains('is-active');
        
        reset(active);
        
        if (active) {
          if (storageKey) {
            try { localStorage.removeItem(storageKey); } catch (e) {}
          }
          return;
        }
        
        if (!panel) return;
        btn.classList.add('is-active');
        btn.setAttribute('aria-pressed', 'true');
        panel.hidden = false;
        if (placeholder) placeholder.hidden = true;
        
        if (storageKey) {
          try { localStorage.setItem(storageKey, target); } catch (e) {}
        }
        
        requestAnimationFrame(function () {
          document.dispatchEvent(new CustomEvent('fab:panel-open', { detail: { panel: panel } }));
          window.dispatchEvent(new Event('resize'));
        });
      });
    });

    let restored = false;
    if (storageKey) {
      try {
        const savedTarget = localStorage.getItem(storageKey);
        if (savedTarget) {
          const targetBtn = buttons.find(function (b) { return b.getAttribute('data-fab-switch-target') === savedTarget; });
          if (targetBtn) {
            const panel = document.getElementById(savedTarget);
            if (panel) {
              reset(false);
              targetBtn.classList.add('is-active');
              targetBtn.setAttribute('aria-pressed', 'true');
              panel.hidden = false;
              if (placeholder) placeholder.hidden = true;
              restored = true;
              requestAnimationFrame(function () {
                document.dispatchEvent(new CustomEvent('fab:panel-open', { detail: { panel: panel } }));
                window.dispatchEvent(new Event('resize'));
              });
            }
          }
        }
      } catch (e) {}
    }

    if (!restored) {
      reset(true);
    }
  });

  const btn = document.getElementById('drawerBtn');
  const close = document.getElementById('drawerClose');
  const drawer = document.getElementById('navDrawer');
  const overlay = document.getElementById('navOverlay');

  if (btn && drawer && overlay) {
    let previousOverflow = '';
    const open = function () { previousOverflow = document.body.style.overflow; drawer.classList.add('open'); overlay.classList.add('open'); document.body.style.overflow = 'hidden'; };
    const shut = function () { drawer.classList.remove('open'); overlay.classList.remove('open'); document.body.style.overflow = previousOverflow; };
    btn.addEventListener('click', open);
    close?.addEventListener('click', shut);
    overlay.addEventListener('click', shut);
    document.addEventListener('keydown', function (event) { if (event.key === 'Escape' && drawer.classList.contains('open')) shut(); });
    drawer.querySelectorAll('a').forEach(function (link) { link.addEventListener('click', shut); });
  }

  // ── 0. Drawer Submenu Accordions (Mobile & Sidebar Outils Toggle) ──
  document.addEventListener('click', function (e) {
    const toggle = e.target.closest('[data-drawer-toggle]');
    if (!toggle) return;
    const group = toggle.closest('.drawer-group');
    if (!group) return;
    const nextOpen = !group.classList.contains('open');
    group.classList.toggle('open', nextOpen);
    toggle.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
  });

  // ── 0c. Mobile Virtual Keyboard & Viewport Collision Guard ──
  if (window.visualViewport) {
    const handleViewportChange = () => {
      const isMobile = window.innerWidth <= 767;
      if (!isMobile) {
        document.body.classList.remove('keyboard-visible');
        return;
      }
      const keyboardOpen = window.visualViewport.height < (window.innerHeight * 0.78);
      document.body.classList.toggle('keyboard-visible', keyboardOpen);
      if (keyboardOpen) {
        const active = document.activeElement;
        if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT')) {
          setTimeout(() => {
            active.scrollIntoView({ behavior: 'smooth', block: 'center' });
          }, 100);
        }
      }
    };
    window.visualViewport.addEventListener('resize', handleViewportChange);
  }

  document.addEventListener('focusin', function (e) {
    if (window.innerWidth <= 767 && e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT')) {
      if (e.target.type !== 'checkbox' && e.target.type !== 'radio') {
        document.body.classList.add('keyboard-visible');
      }
    }
  });
  document.addEventListener('focusout', function () {
    if (window.innerWidth <= 767) {
      setTimeout(() => {
        if (!document.activeElement || !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
          document.body.classList.remove('keyboard-visible');
        }
      }, 150);
    }
  });

  // ── 0b. Robust Navbar Dropdown Click Handler (Conflict-free Bootstrap 5 & Fallback) ──
  document.addEventListener('click', function (e) {
    const trigger = e.target.closest('[data-bs-toggle="dropdown"], .nav-link-menu');
    if (!trigger) {
      const clickedItem = e.target.closest('.dropdown-item');
      const opensNested = clickedItem && (
        clickedItem.matches('[data-bs-toggle="dropdown"], .dropdown-toggle') ||
        clickedItem.nextElementSibling?.classList.contains('dropdown-menu')
      );
      const inFallback = clickedItem && clickedItem.closest('.dropdown-menu.show[data-fab-fallback="1"]');
      if (!e.target.closest('.dropdown') || ((!window.bootstrap?.Dropdown || inFallback) && clickedItem && !opensNested)) {
        document.querySelectorAll('.dropdown.show, .dropdown-menu.show').forEach(function (el) {
          el.classList.remove('show');
          if (el.dataset) delete el.dataset.fabFallback;
        });
        document.querySelectorAll('[data-bs-toggle="dropdown"][aria-expanded="true"], .nav-link-menu[aria-expanded="true"]').forEach(function (el) {
          el.setAttribute('aria-expanded', 'false');
        });
      }
      return;
    }

    // If Bootstrap 5 is active, let Bootstrap manage the dropdown natively to prevent double-toggling (open/close conflict)
    if (window.bootstrap && window.bootstrap.Dropdown) {
      try {
        const instance = window.bootstrap.Dropdown.getOrCreateInstance(trigger);
        if (instance) return;
      } catch (err) {}
    }

    // Fallback if Bootstrap JS is not loaded or fails
    const parent = trigger.closest('.dropdown') || trigger.parentElement;
    if (!parent) return;
    const menu = parent.querySelector('.dropdown-menu');
    if (!menu) return;

    const isShown = menu.classList.contains('show') || parent.classList.contains('show');

    document.querySelectorAll('.dropdown.show, .dropdown-menu.show').forEach(function (el) {
      if (el !== parent && el !== menu) {
        el.classList.remove('show');
        if (el.dataset) delete el.dataset.fabFallback;
      }
    });

    const nextShow = !isShown;
    parent.classList.toggle('show', nextShow);
    menu.classList.toggle('show', nextShow);
    if (nextShow) menu.dataset.fabFallback = '1';
    else delete menu.dataset.fabFallback;
    trigger.setAttribute('aria-expanded', nextShow ? 'true' : 'false');
  });





  // ── 2. Form Auto-Draft UX Protection (Anti-Data Loss) ──
  document.querySelectorAll('form[data-auto-save-draft]').forEach(function(form) {
    const formId = form.id || form.action || window.location.pathname;
    const storageKey = 'fab_draft_' + formId;

    const escAttr = (n) => (window.CSS && typeof window.CSS.escape === 'function')
      ? window.CSS.escape(n)
      : String(n).replace(/["\\]/g, '\\$&');

    // Restore draft on load
    try {
      const saved = sessionStorage.getItem(storageKey);
      if (saved) {
        const data = JSON.parse(saved);
        Object.keys(data).forEach(function(name) {
          const inputs = form.querySelectorAll(`[name="${escAttr(name)}"]`);
          if (!inputs.length) return;
          const val = data[name];
          const first = inputs[0];
          if (first.type === 'checkbox') {
            if (Array.isArray(val)) {
              inputs.forEach(function(inp) { inp.checked = val.includes(inp.value); });
            } else {
              inputs.forEach(function(inp) { inp.checked = Boolean(val); });
            }
          } else if (first.type === 'radio') {
            inputs.forEach(function(inp) { inp.checked = (inp.value === val); });
          } else if (!first.value) {
            first.value = val;
          }
        });
      }
    } catch(e) {}

    // Auto-save inputs to draft
    const saveDraft = function() {
      try {
        const draft = {};
        Array.from(form.elements).forEach(function(el) {
          const key = el.name;
          if (!key || key.includes('password') || key.includes('csrf') || el.type === 'file') return;
          if (el.type === 'checkbox') {
            const group = form.querySelectorAll(`[name="${escAttr(key)}"]`);
            if (group.length > 1) {
              if (!Array.isArray(draft[key])) draft[key] = [];
              if (el.checked) draft[key].push(el.value);
            } else {
              draft[key] = el.checked;
            }
          } else if (el.type === 'radio') {
            if (el.checked) draft[key] = el.value;
          } else if (typeof el.value === 'string') {
            draft[key] = el.value;
          }
        });
        sessionStorage.setItem(storageKey, JSON.stringify(draft));
      } catch(e) {}
    };
    form.addEventListener('input', saveDraft);
    form.addEventListener('change', saveDraft);

    // Clear draft on successful submit
    form.addEventListener('submit', function() {
      try { sessionStorage.removeItem(storageKey); } catch(e) {}
    });
  });

  window.openInvoice = window.openInvoice || openInvoice;
}
