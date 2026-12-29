(() => {
  const form = document.querySelector('#classeur form.register-inline');
  if (!form) return;
  const dialog = form.closest('dialog');
  const status = form.querySelector('#grid-sync');
  const directory = document.querySelector('#register-list');
  const book = new URL(form.getAttribute('action'), location.href).searchParams.get('book');
  const money = new Intl.NumberFormat('fr-FR', {minimumFractionDigits:2, maximumFractionDigits:2});
  const cents = value => Math.round(Number(value.trim().replace(',', '.') || '0') * 100);
  const fields = row => [...row.querySelectorAll('input[data-cell]')];
  let pending = Promise.resolve();
  function show(message, failed = false) {
    status.textContent = message;
    status.classList.toggle('text-danger', failed);
    status.classList.toggle('text-success', !failed);
    if (failed) status.scrollIntoView({block:'nearest'});
  }
  function refreshBalances(row, difference) {
    if (!difference) return;
    for (const cell of form.querySelectorAll('td[data-running]')) {
      if (Number(cell.parentElement.dataset.number) < Number(row.dataset.number)) continue;
      const balance = (cents(cell.dataset.running) + difference) / 100;
      cell.dataset.running = String(balance);
      cell.textContent = money.format(balance);
    }
    form.dispatchEvent(new CustomEvent('register:balance', {detail:difference}));
  }
  async function save(row) {
    if (!row.dataset.dirty) return;
    const inputs = fields(row);
    const values = Object.fromEntries(inputs.map(input => [input.dataset.cell, input.value.trim()]));
    for (const input of inputs) {
      const field = input.dataset.cell;
      const invalid = (field === 'day' && !values.day) ||
        (input.inputMode === 'decimal' && values[field] && !/^\d{1,13}([.,]\d{1,2})?$/.test(values[field]));
      if (invalid) {
        input.setAttribute('aria-invalid', 'true');
        show('Ligne ' + row.dataset.number + ' : vérifiez la date et les montants.', true);
        return;
      }
    }
    const amount = field => cents(values[field]) - cents(row.querySelector('[data-cell=' + field + ']').defaultValue);
    const difference = amount('debit') - amount('credit');
    const body = new URLSearchParams({
      ...values, book, folder:directory.dataset.folder, index:row.dataset.history, number:row.dataset.number,
      digest:form.elements.digest.value, csrf_token:form.elements.csrf_token.value
    });
    try {
      show('Enregistrement…');
      const response = await fetch('/bons/registre/historique', {method:'POST', body});
      const data = await response.json();
      if (!response.ok || !data.saved) throw new Error(data.detail || 'Modification refusée.');
      form.elements.digest.value = data.digest;
      dialog.dataset.digest = data.digest;
      for (const input of inputs) {
        input.defaultValue = values[input.dataset.cell];
        input.nextElementSibling.textContent = input.defaultValue;
      }
      refreshBalances(row, difference);
      if (inputs.every(input => input.value.trim() === input.defaultValue)) delete row.dataset.dirty;
      if (!form.querySelector('[data-dirty]') && !form.dataset.draft) delete dialog.dataset.dirty;
      show('Ligne ' + row.dataset.number + ' enregistrée');
      document.dispatchEvent(new Event('register:history-saved'));
    } catch (error) {
      show(error instanceof SyntaxError ? 'Vérifiez votre connexion avant de réessayer.' : error.message, true);
    }
  }
  function enqueue(row) {
    if (row.dataset.dirty) pending = pending.then(() => save(row));
  }
  dialog.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (!form.querySelector('.history-row[data-dirty]')) return;
    event.preventDefault();
    pending.then(() => {
      if (!form.dataset.draft && !form.querySelector('.history-row[data-dirty]')) location.assign(link.href);
    });
  });
  form.addEventListener('input', event => {
    const row = event.target.closest('.history-row');
    if (!row) return;
    event.target.removeAttribute('aria-invalid');
    row.dataset.dirty = '1';
  });
  form.addEventListener('focusout', event => {
    const row = event.target.closest('.history-row');
    if (row && !row.contains(event.relatedTarget)) enqueue(row);
  });
  form.addEventListener('keydown', event => {
    const row = event.target.closest('.history-row');
    if (!row) return;
    const shortcut = (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's';
    if (event.key === 'Enter' || shortcut) {
      event.preventDefault();
      event.stopImmediatePropagation();
      enqueue(row);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      for (const input of fields(row)) {
        input.value = input.defaultValue;
        input.removeAttribute('aria-invalid');
      }
      delete row.dataset.dirty;
      if (!form.querySelector('[data-dirty]') && !form.dataset.draft) delete dialog.dataset.dirty;
      show('');
    }
  }, true);
})();
