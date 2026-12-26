let _formsListenersBound = false;

function bindFormEventListeners() {
  if (_formsListenersBound) return;
  _formsListenersBound = true;

  document.addEventListener('submit', function (event) {
    if (event.defaultPrevented) return;
    const form = event.target;
    if (!form || form.dataset.noSpinner || form.hasAttribute('data-no-spinner') || form.target === '_blank') return;
    if ((form.method || '').toLowerCase() === 'get') return;

    if (form.dataset.submitting === 'true') {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    
    const button = form.querySelector('button[type="submit"], input[type="submit"], button:not([type])');
    if (!button || button.classList.contains('is-loading')) return;

    form.dataset.submitting = 'true';
    
    button.classList.add('is-loading', 'disabled');
    const originalHTML = button.innerHTML;

    button.setAttribute('data-original-html', originalHTML);
    
    button.innerHTML = '<span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true"></span>' + originalHTML;
    
    setTimeout(() => {
      button.disabled = true;
    }, 0);
    
    setTimeout(() => {
      if (button.classList.contains('is-loading')) {
        button.classList.remove('is-loading', 'disabled');
        button.disabled = false;
        button.innerHTML = originalHTML;
        form.dataset.submitting = 'false';
      }
    }, 8000);

  });
  document.addEventListener('fab:sale-total', event => {
    const form = event.target.closest('form');
    updateClientCreditStatus(form?.querySelector('select[name="client_id"]'));
  });

  document.addEventListener('change', function (event) {
    const target = event.target;
    if (!target) return;
    if (target.matches('select[name="client_id"]') || target.matches('select[name="sale_type"]') || target.id === 'clientSelect' || target.id === 'saleTypeSelect') {
      const form = target.closest('form') || document;
      const clientSelect = form.querySelector('select[name="client_id"]') || document.getElementById('clientSelect');
      if (clientSelect) updateClientCreditStatus(clientSelect);
    }
  });

  document.addEventListener('click', function (event) {
    const target = event.target.closest('[data-confirm]');
    if (!target) return;
    
    const message = target.getAttribute('data-confirm') || "Êtes-vous sûr de vouloir effectuer cette action ?";
    if (!confirm(message)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);

  bindCounterKeyboardShortcuts();
}

function parseDecimalParts(value) {
  const cleaned = String(value ?? '0')
    .trim()
    .replace(/[\s\u00a0\u202f]/g, '')
    .replace(',', '.');
  if (!cleaned) return null;
  const match = cleaned.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) return null;
  const sign = match[1] === '-' ? -1n : 1n;
  const frac = match[3] || '';
  const absDigits = BigInt(match[2] + frac);
  return { sign, digits: absDigits < 0n ? -absDigits : absDigits, scale: frac.length };
}

function roundScaledToCentsHalfEven(sign, absDigits, scale) {
  if (absDigits === 0n) return 0;
  let cents;
  if (scale <= 2) {
    cents = absDigits * (10n ** BigInt(2 - scale));
  } else {
    const divisor = 10n ** BigInt(scale - 2);
    const quotient = absDigits / divisor;
    const remainder = absDigits % divisor;
    const twiceRem = remainder * 2n;
    if (twiceRem > divisor) {
      cents = quotient + 1n;
    } else if (twiceRem === divisor) {
      cents = (quotient % 2n === 1n) ? quotient + 1n : quotient;
    } else {
      cents = quotient;
    }
  }
  return Number(sign * cents);
}

/** Arrondit un nombre décimal au centime selon ROUND_HALF_EVEN (demi au pair). */
export function toCentsHalfEven(value) {
  const parsed = parseDecimalParts(value);
  if (!parsed) return 0;
  return roundScaledToCentsHalfEven(parsed.sign, parsed.digits, parsed.scale);
}

/** Calcule le produit exact quantité × prix unitaire puis arrondit la ligne en centimes (ROUND_HALF_EVEN). */
export function lineTotalCents(quantity, unitPrice) {
  const q = parseDecimalParts(quantity);
  const p = parseDecimalParts(unitPrice);
  if (!q || !p) return 0;
  return roundScaledToCentsHalfEven(q.sign * p.sign, q.digits * p.digits, q.scale + p.scale);
}

export function updateClientCreditStatus(clientSelectEl) {
  if (!clientSelectEl) return;
  const form = clientSelectEl.closest('form');
  const scope = form || document;
  const badge = scope.querySelector('.client-credit-badge') 
    || document.getElementById('clientCreditBadge')
    || document.getElementById('saleEditClientCreditBadge')
    || document.getElementById('paymentClientCreditBadge')
    || document.getElementById('paymentEditClientCreditBadge');
  if (!badge) return;

  const opt = clientSelectEl.selectedOptions ? clientSelectEl.selectedOptions[0] : null;
  if (!opt || !opt.value) {
    badge.style.display = 'none';
    badge.innerHTML = '';
    return;
  }

  const limitCents = toCentsHalfEven(opt.dataset.creditLimit);
  const limit = limitCents > 0 ? limitCents / 100 : null;

  const totalEl = scope.querySelector('#saleDocumentTotal');
  const previous = totalEl?.dataset.originalClient === opt.value ? toCentsHalfEven(totalEl.dataset.originalDebt) : 0;
  const balanceCents = toCentsHalfEven(opt.dataset.balance) - previous;
  const balance = balanceCents / 100;
  let currentSaleTotalCents = 0;
  if (totalEl) {
    if (totalEl.dataset?.totalCents !== undefined && totalEl.dataset.totalCents !== '') {
      const parsedInt = Number.parseInt(totalEl.dataset.totalCents, 10);
      currentSaleTotalCents = Number.isFinite(parsedInt) ? parsedInt : 0;
    } else {
      const rawTxt = totalEl.value || totalEl.textContent || '0';
      currentSaleTotalCents = toCentsHalfEven(rawTxt.replace(/[^\d.,-]/g, ''));
    }
  }
  const currentSaleTotal = currentSaleTotalCents / 100;

  const saleTypeEl = form
    ? form.querySelector('select[name="sale_type"]')
    : (document.getElementById('saleTypeSelect') || document.getElementById('saleEditTypeSelect'));
  const isCredit = saleTypeEl ? (saleTypeEl.value === 'credit' || saleTypeEl.value === 'dette') : true;

  const newProjectedCents = balanceCents + (isCredit ? currentSaleTotalCents : 0);
  const newProjected = newProjectedCents / 100;

  badge.style.display = 'block';

  if (limit !== null && isCredit && newProjectedCents > limitCents) {
    badge.className = 'client-credit-badge alert alert-danger p-2 mt-2 mb-0 small';
    badge.innerHTML = `
      <div class="fw-bold mb-1"><i class="bi bi-exclamation-triangle-fill me-1"></i>Plafond de crédit dépassé !</div>
      <div>Encours actuel : <strong>${balance.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong> + Vente : <strong>${currentSaleTotal.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></div>
      <div>Nouveau solde : <span class="text-danger fw-bold">${newProjected.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</span> &gt; Plafond : <strong>${limit.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></div>
      <div class="form-check mt-2 pt-1 border-top border-danger-subtle">
        <input class="form-check-input" type="checkbox" name="allow_overlimit" id="allowOverlimitCheck" value="1">
        <label class="form-check-label fw-medium" for="allowOverlimitCheck">Forcer l'autorisation de crédit exceptionnel</label>
      </div>
    `;
  } else if (limit !== null) {
    const remaining = Math.max(0, limit - newProjected);
    const isWarning = limit > 0 && (newProjected / limit) >= 0.8;
    const alertClass = isWarning ? 'alert-warning' : 'alert-info';
    badge.className = `client-credit-badge alert ${alertClass} p-2 mt-2 mb-0 small`;
    badge.innerHTML = `
      <div class="d-flex justify-content-between align-items-center">
        <span><i class="bi bi-shield-check me-1"></i>Encours : <strong>${balance.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></span>
        <span>Plafond : <strong>${limit.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></span>
      </div>
      <div class="text-muted mt-1">Crédit disponible : <strong class="text-success">${remaining.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></div>
    `;
  } else if (balance > 0) {
    badge.className = 'client-credit-badge alert alert-warning p-2 mt-2 mb-0 small';
    badge.innerHTML = `
      <div><i class="bi bi-clock-history me-1"></i>Créance client en cours : <strong class="text-danger">${balance.toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong> (Plafond illimité)</div>
    `;
  } else if (balance < 0) {
    badge.className = 'client-credit-badge alert alert-success p-2 mt-2 mb-0 small';
    badge.innerHTML = `
      <div><i class="bi bi-check-circle me-1"></i>Avance disponible : <strong class="text-success">${Math.abs(balance).toLocaleString('fr-FR', {minimumFractionDigits: 2})} DA</strong></div>
    `;
  } else {
    badge.className = 'client-credit-badge alert alert-secondary p-2 mt-2 mb-0 small text-muted';
    badge.innerHTML = `<div><i class="bi bi-person-check me-1"></i>Client à jour (aucun encours). Plafond illimité.</div>`;
  }
}

function bindCounterKeyboardShortcuts() {
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
    const target = e.target;
    if (!target) return;

    // Inside sale or purchase lines
    if (target.classList.contains('sale-item') || target.classList.contains('purchase-material')) {
      e.preventDefault();
      const row = target.closest('.doc-line-card') || target.closest('.doc-line-grid');
      if (row) {
        const qtyInput = row.querySelector('.sale-qty, .purchase-qty, input[name="quantity[]"]');
        if (qtyInput) qtyInput.focus();
      }
    } else if (target.classList.contains('sale-qty') || target.classList.contains('purchase-qty')) {
      e.preventDefault();
      const row = target.closest('.doc-line-card') || target.closest('.doc-line-grid');
      if (row) {
        const priceInput = row.querySelector('.sale-price, .purchase-price, input[name="unit_price[]"]');
        if (priceInput) priceInput.focus();
      }
    } else if (target.classList.contains('sale-price') || target.classList.contains('purchase-price')) {
      e.preventDefault();
      const isSale = target.classList.contains('sale-price');
      const addBtn = isSale ? document.getElementById('addSaleLine') : document.getElementById('addPurchaseLine');
      if (addBtn) {
        addBtn.click();
        setTimeout(() => {
          const container = document.getElementById(isSale ? 'saleLines' : 'purchaseLines');
          if (container) {
            const rows = container.querySelectorAll('.doc-line-card');
            const lastRow = rows[rows.length - 1];
            if (lastRow) {
              const nextSelect = lastRow.querySelector('select');
              if (nextSelect) nextSelect.focus();
            }
          }
        }, 60);
      }
    }
  });
}

export function initFormsModule() {
  const token = window.fabApi?.csrfToken || document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
  if (token) {
    document.querySelectorAll('form[method="post"],form[method="POST"]').forEach(function (form) {
      if (form.querySelector('input[name="csrf_token"]')) return;
      const input = document.createElement('input');
      input.type = 'hidden';
      input.name = 'csrf_token';
      input.value = token;
      form.appendChild(input);
    });
    window.fabCsrfToken = token;
  }

  const _getLocalDate = typeof window.getLocalDateISO === 'function' 
    ? window.getLocalDateISO 
    : function(d) {
        const dt = d || new Date();
        return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
      };
  const today = _getLocalDate();
  document.querySelectorAll('input[type="date"]').forEach(function (input) {
    if (input.dataset.noAutoDate === '1') return;
    if (input.value) return;
    const form = input.closest('form');
    if (form && (form.method || 'get').toLowerCase() === 'get') return;
    input.value = today;
  });

  bindFormEventListeners();
  resetSubmittingButtons();
  document.querySelectorAll('select[name="client_id"]').forEach(selectEl => {
    if (selectEl.value && selectEl.closest('form')?.querySelector('#saleDocumentTotal')) {
      updateClientCreditStatus(selectEl);
    }
  });
}

export function resetSubmittingButtons(root) {
  const scope = root || (typeof document !== 'undefined' ? document : null);
  if (!scope) return;
  scope.querySelectorAll('button.is-loading, input.is-loading').forEach(button => {
    button.classList.remove('is-loading', 'disabled');
    button.disabled = false;
    const originalHTML = button.getAttribute('data-original-html');
    if (originalHTML) {
      button.innerHTML = originalHTML;
    }
  });
  scope.querySelectorAll('form[data-submitting="true"]').forEach(form => {
    form.dataset.submitting = 'false';
  });
}

if (typeof window !== 'undefined') {
  window.addEventListener('pageshow', () => {
    resetSubmittingButtons();
  });
}
