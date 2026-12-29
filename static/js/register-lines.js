(() => {
  const editor = document.querySelector('[data-order-editor]');
  if (!editor || editor.dataset.ready) return;
  editor.dataset.ready = '1';
  const form = editor.closest('form');
  const rows = editor.querySelector('[data-rows]');
  const grid = rows.closest('.register-grid');
  const payment = grid && form.elements.payment;
  const nextRow = grid && document.createElement('tbody');
  const sample = rows.firstElementChild.cloneNode(true);
  const items = [...editor.querySelectorAll('datalist option')];
  const fold = text => text.trim().toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ');
  const number = value => Number(value.replace(/\s/g, '').replace(',', '.'));
  const field = (row, key) => row.querySelector('[data-field="' + key + '"]');
  const money = new Intl.NumberFormat('fr-FR', {minimumFractionDigits:2, maximumFractionDigits:2});
  const qtyFormat = new Intl.NumberFormat('fr-FR', {maximumFractionDigits:4});
  const error = editor.querySelector('[data-error]');
  const names = new Map();
  for (const item of items) {
    for (const name of [item.value, ...item.dataset.aliases.split('|')].map(fold).filter(Boolean)) {
      names.set(name, names.has(name) ? null : item);
    }
  }
  function parseLabel(text) {
    const raw = text.trim();
    if (names.has(fold(raw))) return null;
    const parts = raw.match(/^(\d{1,9}(?:[.,]\d{1,4})?)\s*(?:(quintaux|quintal|qts?|qx?|kgs?|sacs?)\s*(?:(?:de\s+)?(25|40|50)\s*kg\s*)?)?([a-zÀ-ÿ ]+)$/i);
    if (!parts) return null;
    const [,qty,kind = '',bag,designation] = parts;
    const name = designation.trim();
    if (!name || (bag && !/^sac/i.test(kind))) return null;
    const unit = /^q/i.test(kind) ? '100' : /^kg/i.test(kind) ? '1' : bag || '';
    return {name, qty, unit, bagsOnly:/^sac/i.test(kind) && !bag};
  }
  function proposeAmount(input, rate, quantity, unit) {
    if (input.dataset.manual) return;
    const total = rate * quantity * Number(unit);
    input.value = Number.isFinite(total) && total > 0 ? String(Math.round(total * 100) / 100) : '';
  }
  function gridBalance(row, index, cents, invalid) {
    const first = rows.firstElementChild;
    row.querySelector('th').textContent = Number(rows.dataset.first) + index;
    if (index) row.cells[1].textContent = form.elements.day.value.split('-').reverse().join('/');
    payment.disabled = rows.children.length > 1;
    const paying = Boolean(payment.value.trim());
    const mixed = paying && (field(first, 'amount').value.trim() ||
      !['','versement','verse'].includes(fold(field(first, 'name').value)));
    payment.setCustomValidity(mixed ? 'Enregistrez le versement séparément de la vente.' : '');
    field(row, 'amount').required = field(row, 'name').required = !paying;
    const balance = Math.round(Number(rows.dataset.balance) * 100) +
      (form.elements.kind.value === 'cash' ? 0 : cents) - Math.round(number(payment.value) * 100);
    row.querySelector('[data-balance-output]').textContent = mixed || invalid || !Number.isFinite(balance)
      ? '—' : money.format(balance / 100);
    row.querySelector('[data-remove]').setAttribute('aria-label', 'Retirer la ligne ' + (index + 1));
  }
  function update() {
    let cents = 0;
    let kg = 0;
    let complete = true;
    let invalid = false;
    [...rows.children].forEach((row, index) => {
      row.setAttribute('aria-label', 'Ligne ' + (index + 1));
      for (const input of row.querySelectorAll('[data-field]')) {
        input.name = 'line_' + index + '_' + input.dataset.field;
      }
      const input = field(row, 'name');
      const parsed = parseLabel(input.value);
      const label = fold(parsed?.name || input.value);
      const entered = number(field(row, 'qty').value);
      const quantity = parsed ? number(parsed.qty) : entered;
      const amount = field(row, 'amount');
      const stock = field(row, 'stock');
      const match = names.get(label);
      stock.hidden = !items.length || !label || Boolean(match);
      if (match || !label) stock.value = '';
      const product = match || items.find(item => item.dataset.id === stock.value);
      const info = row.querySelector('[data-info]');
      const unit = field(row, 'unit');
      const rate = product ? number(product.dataset.rate) : 0;
      if (grid) proposeAmount(amount, rate, quantity, unit.value || parsed?.unit);
      const total = number(amount.value);
      if (!Number.isFinite(total) || total < 0) invalid = true;
      const sizes = parsed?.bagsOnly ? [25,40,50] : [1,25,40,50,100];
      const conflict = (parsed && entered !== 1 && entered !== quantity) ||
        (unit.value && ((parsed?.unit && unit.value !== parsed.unit) || !sizes.includes(Number(unit.value))));
      input.setCustomValidity(conflict ? 'Vérifiez la quantité et l’unité dans la désignation.' : '');
      const weight = Number(unit.value || parsed?.unit) || sizes.find(size =>
        rate > 0 && Math.abs(rate * size * quantity - total) < 0.000001);
      let message = '';
      if (Number.isFinite(total) && total > 0) cents += Math.round(total * 100);
      if (conflict) message = input.validationMessage;
      else if (!label) message = 'Sélectionnez un article ou écrivez votre désignation.';
      else if (!(quantity > 0 && total > 0)) message = product ? product.value + (rate ? ' · ' + money.format(rate) + ' DA/kg' : '') : 'Indiquez le montant de la ligne.';
      else if (!weight) message = product ? product.value + ' · Choisissez une unité pour ce prix.' : 'Précisez l’unité ou sélectionnez un produit.';
      else {
        const unitName = [...unit.options].find(option => Number(option.value) === weight).text;
        message = (product ? product.value : 'Produit hors catalogue') + ' · ' + qtyFormat.format(quantity) + ' × ' + unitName +
          ' · ' + money.format(total / quantity) + ' DA/unité · ' + qtyFormat.format(quantity * weight) + ' kg';
        kg += quantity * weight;
      }
      if (conflict || !label || !weight || !(quantity > 0 && total > 0)) complete = false;
      info.textContent = grid && !label ? '' : message;
      if (grid) gridBalance(row, index, cents, invalid);
      row.querySelector('[data-remove]').disabled = rows.children.length === 1 && !label && !total && !payment?.value;
    });
    editor.querySelector('[data-total]').textContent = money.format(cents / 100) + ' DA';
    editor.querySelector('[data-weight]').textContent = rows.children.length +
      (rows.children.length > 1 ? ' lignes' : ' ligne') + (complete ? ' · ' + qtyFormat.format(kg) + ' kg' : '');
    const paying = Boolean(payment?.value.trim());
    if (grid) {
      nextRow.hidden = rows.hidden || rows.children.length >= 50 || paying || blank();
      nextRow.querySelector('th').textContent = Number(rows.dataset.first) + rows.children.length;
    } else editor.querySelector('[data-add]').disabled = rows.children.length >= 50;
    if (paying) {
      editor.querySelector('[data-weight]').textContent = 'Versement';
      editor.querySelector('[data-total]').textContent = Number.isFinite(number(payment.value))
        ? money.format(number(payment.value)) + ' DA' : '—';
    }
  }
  function populate(row, values) {
    for (const input of row.querySelectorAll('[data-field]')) {
      input.value = values[input.dataset.field] || (input.dataset.field === 'qty' ? '1' : '');
    }
    if (values.amount) field(row, 'amount').dataset.manual = '1';
  }
  function create(values = {}) {
    const row = sample.cloneNode(true);
    if (grid && rows.children.length) {
      row.removeAttribute('id');
      row.querySelector('[data-balance-output]').removeAttribute('id');
      row.cells[1].replaceChildren();
      row.cells[4].replaceChildren();
    }
    populate(row, values);
    rows.append(row);
    return row;
  }
  function blank() {
    const row = rows.lastElementChild;
    return !field(row,'name').value && !field(row,'amount').value;
  }
  function changed() {
    form.querySelector('#confirmation')?.remove();
    form.querySelector('[data-result]')?.remove();
    if (error) error.textContent = '';
    update();
  }
  function parseEntries(value) {
    return value.trim().split(/\s*(?:\+|\bet\b|\n)\s*/i).map(part => {
      const parts = part.match(/^(.+?)(?:\s*[:=]\s*|\s+)((?:\d{1,3}(?:[ \u202f]\d{3}){1,3}|\d{1,12})(?:[.,]\d{1,2})?)\s*(?:da)?$/i);
      if (!parts) return null;
      const parsed = parseLabel(parts[1]);
      if (!parsed) return null;
      return {...parsed, name:parsed.bagsOnly ? parts[1] : parsed.name, amount:parts[2]};
    });
  }
  function expandEntries(input, value) {
    const row = input.closest('.order-row');
    const entries = parseEntries(value);
    if (entries.some(item => !item) || row !== rows.lastElementChild ||
        rows.children.length + entries.length > 51 || payment.value || field(row, 'amount').value) {
      error.textContent = 'Utilisez la dernière ligne vide : quantité, produit et montant en DA.';
      return;
    }
    populate(row, entries.shift());
    for (const entry of entries) create(entry);
    changed();
    input.dispatchEvent(new Event('input', {bubbles:true}));
    field(rows.lastElementChild, 'amount').focus();
  }
  function continueSale() {
    if (blank()) field(rows.lastElementChild, 'name').focus();
    else if (!nextRow.hidden) {
      const next = create();
      changed();
      field(next, 'name').focus();
      next.scrollIntoView({block:'nearest'});
    }
  }
  if (grid) {
    nextRow.className = 'blank-line';
    const empty = nextRow.insertRow();
    empty.append(document.createElement('th'));
    for (let column = 1; column < rows.firstElementChild.cells.length; column++) empty.insertCell();
    empty.tabIndex = 0;
    empty.setAttribute('aria-label', 'Ligne vide suivante');
    empty.addEventListener('click', continueSale);
    empty.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        continueSale();
      }
    });
    rows.after(nextRow);
    const edits = JSON.parse(form.dataset.edits);
    form.addEventListener('register:balance', event => {
      const shift = value => String((Math.round(number(value) * 100) + event.detail) / 100);
      rows.dataset.balance = shift(rows.dataset.balance);
      for (const item of Object.values(edits)) item.balance = shift(item.balance);
      update();
    });
    for (const [first, item] of Object.entries(edits)) {
      for (const number of item.numbers.slice(1)) {
        const row = grid.querySelector('[data-number="' + number + '"]');
        if (row) {
          row.classList.add('editable-line');
          row.dataset.group = first;
        }
      }
    }
    function edit(button, column, number) {
      const item = edits[button.dataset.editRow];
      if (!item) return;
      if (form.dataset.draft && (!blank() || payment.value || rows.children.length > 1)) {
        saveDraft();
        return;
      }
      if (form.elements.replace) {
        for (const previous of grid.querySelectorAll('tr[data-number][hidden]')) previous.hidden = false;
        form.elements.replace.remove();
        form.elements.event.remove();
      }
      delete form.dataset.draft;
      const first = rows.firstElementChild;
      while (rows.children.length > 1) rows.lastElementChild.remove();
      const original = button.closest('tr');
      const following = document.createElement('tbody');
      while (original.nextElementSibling) following.append(original.nextElementSibling);
      original.parentElement.after(rows, nextRow, following);
      for (const number of item.numbers) {
        const source = grid.querySelector('[data-number="' + number + '"]');
        if (source) source.hidden = true;
      }
      rows.hidden = false;
      editor.querySelector('.register-toolbar').hidden = false;
      rows.classList.add('editing');
      rows.dataset.first = item.numbers[0];
      rows.dataset.balance = item.balance;
      for (const name of ['replace','event']) {
        const hidden = document.createElement('input');
        Object.assign(hidden, {type:'hidden', name, value:item.event});
        form.append(hidden);
      }
      form.elements.day.value = item.day;
      form.elements.kind.value = item.kind === 'cash' ? 'cash' : 'credit';
      payment.value = item.amount || '';
      populate(first, item.lines[0] || {});
      for (const line of item.lines.slice(1)) create(line);
      editor.querySelector('.edit-banner').hidden = false;
      editor.querySelector('[data-edit-title]').textContent = 'Modification n° ' + item.event;
      editor.querySelector('[data-discard]').onclick = () => location.reload();
      editor.querySelector('[data-cancel-event]').onclick = () => {
        form.requestSubmit(form.querySelector('button[value=remove]'));
      };
      changed();
      const selected = rows.children[item.numbers.indexOf(number)] || first;
      const target = column === 1 ? form.elements.day : item.amount ? payment :
        field(selected, column === 3 ? 'amount' : 'name');
      target.focus();
      target.scrollIntoView({block:'nearest'});
    }
    grid.addEventListener('click', event => {
      const source = event.target.closest('tr[data-number]');
      if (!source) return;
      const button = source.dataset.group ? grid.querySelector('[data-edit-row="' + source.dataset.group + '"]') :
        source.querySelector('[data-edit-row]');
      if (button) edit(button, event.target.closest('td')?.cellIndex, Number(source.dataset.number));
    });
    const save = form.querySelector('button[value=save]');
    const dialog = form.closest('dialog');
    const status = form.querySelector('#grid-sync');
    let afterSave = '';
    function saveDraft() {
      if (!dialog.open || !form.dataset.draft || save.disabled || rows.hidden || form.querySelector('.history-row[data-dirty]')) return;
      if (!payment.value && blank()) return;
      if (form.checkValidity()) form.requestSubmit(save);
    }
    dialog.addEventListener('click', event => {
      const link = event.target.closest('a[href]');
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || !form.dataset.draft) return;
      if (blank() && !payment.value && rows.children.length === 1) return;
      event.preventDefault();
      if (!form.reportValidity() || form.querySelector('.history-row[data-dirty]')) return;
      afterSave = link.href;
      saveDraft();
    });
    const outsideEntry = target => !form.contains(target) || target === grid || target.closest('.history-row');
    form.addEventListener('focusout', event => {
      if ((!rows.contains(event.target) && event.target !== form.elements.kind) || event.target.closest('button')) return;
      if (!outsideEntry(event.relatedTarget)) return;
      setTimeout(() => {
        if (outsideEntry(document.activeElement)) saveDraft();
      }, 0);
    });
    async function post(body) {
      const response = await fetch(form.getAttribute('action'), {method:'POST', body, headers:{Accept:'application/json'}});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Enregistrement refusé.');
      return result;
    }
    async function confirmCancellation(result) {
      const confirmation = dialog.querySelector('#confirmation');
      confirmation.querySelector('[data-cancel-lines]').replaceChildren(...result.lines.map(line => {
        const detail = document.createElement('div');
        detail.textContent = line;
        return detail;
      }));
      confirmation.querySelector('[data-cancel-balance]').textContent = result.projected + ' DA';
      confirmation.returnValue = '';
      confirmation.showModal();
      await new Promise(resolve => confirmation.addEventListener('close', resolve, {once:true}));
      return confirmation.returnValue === 'confirm';
    }
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const removing = event.submitter?.value === 'remove';
      if (save.disabled || rows.hidden || (!removing && form.elements.replace && !form.dataset.draft)) return;
      if (form.querySelector('.history-row[data-dirty]')) {
        error.textContent = 'Terminez la correction de la ligne précédente.';
        return;
      }
      const body = new FormData(form);
      body.set('action', removing ? 'remove' : 'save');
      body.set('payment', payment.value);
      save.disabled = true;
      dialog.dataset.saving = '1';
      status.textContent = removing ? '' : 'Enregistrement…';
      grid.inert = true;
      error.textContent = '';
      try {
        let result = await post(body);
        if (removing) {
          if (!await confirmCancellation(result)) {
            grid.inert = false;
            delete dialog.dataset.saving;
            save.disabled = false;
            return;
          }
          status.textContent = 'Enregistrement…';
          result = await post(new URLSearchParams({...result.fields, action:'confirm', csrf_token:form.elements.csrf_token.value}));
        }
        if (!result.saved) throw new Error('Enregistrement refusé.');
        const destination = new URL(location.href);
        destination.searchParams.delete('page');
        destination.searchParams.delete('stale');
        destination.hash = 'classeur';
        delete dialog.dataset.dirty;
        if (afterSave) location.assign(afterSave);
        else if (destination.search === location.search) location.reload();
        else location.replace(destination);
      } catch (failure) {
        afterSave = '';
        error.textContent = failure instanceof SyntaxError ? 'Vérifiez votre connexion et les opérations avant de réessayer.' : failure.message;
        grid.inert = false;
        delete dialog.dataset.saving;
        save.disabled = false;
        status.textContent = '';
        error.scrollIntoView({block:'nearest'});
      }
    });
    form.closest('dialog').addEventListener('keydown', event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && !rows.hidden) {
        event.preventDefault();
        if (!save.disabled) form.requestSubmit(save);
      }
    });
    editor.addEventListener('paste', event => {
      if (event.target.dataset.field !== 'name') return;
      const value = event.clipboardData.getData('text');
      if (!/[\n\t]/.test(value.trim())) return;
      event.preventDefault();
      expandEntries(event.target, value);
    });
  }
  editor.addEventListener('change', event => {
    if (event.target.dataset.field !== 'name') return;
    const input = event.target;
    const parsed = parseLabel(input.value);
    if (!parsed || !input.validity.valid) return;
    const row = input.closest('.order-row');
    field(row, 'qty').value = parsed.qty;
    if (parsed.unit) field(row, 'unit').value = parsed.unit;
    if (!parsed.bagsOnly) input.value = parsed.name;
    changed();
  });
  editor.addEventListener('input', event => {
    if (event.target.dataset.cell) return;
    if (grid) form.dataset.draft = '1';
    if (grid && event.target.dataset.field) {
      const amount = field(event.target.closest('.order-row'), 'amount');
      if (event.target === amount) amount.dataset.manual = '1';
      else if (!amount.value) delete amount.dataset.manual;
    }
    if (event.target.dataset.field === 'name') field(event.target.closest('.order-row'),'stock').value = '';
    changed();
  });
  editor.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-add')) {
      if (rows.children.length < 50) field(create(), 'name').focus();
    } else if (button.hasAttribute('data-remove')) {
      if (grid) form.dataset.draft = '1';
      const row = button.closest('.order-row');
      if (grid && row === rows.firstElementChild) {
        const next = row.nextElementSibling;
        if (next) {
          next.id = row.id;
          next.querySelector('[data-balance-output]').id = 'grid-balance';
          next.cells[1].replaceChildren(form.elements.day);
          next.cells[4].replaceChildren(payment);
        } else {
          payment.value = '';
          for (const input of row.querySelectorAll('[data-field]')) {
            delete input.dataset.manual;
            input.value = input.dataset.field === 'qty' ? '1' : '';
          }
        }
      }
      if (!grid || rows.children.length > 1) row.remove();
      if (!rows.children.length) create();
      if (grid && rows.children.length === 1 && blank() && !payment.value) delete form.dataset.draft;
      field(rows.lastElementChild, 'name').focus();
    } else if (button.hasAttribute('data-parse')) {
      const area = editor.querySelector('[data-paste]');
      const entries = parseEntries(area.value);
      if (entries.some(entry => !entry) || entries.length + rows.children.length - Number(blank()) > 50) {
        error.textContent = 'Vérifiez chaque ligne : quantité, produit et montant (50 lignes maximum).';
        return;
      }
      if (blank()) rows.lastElementChild.remove();
      for (const entry of entries) create(entry);
      area.value = '';
      area.closest('details').open = false;
    } else if (button.hasAttribute('data-hint')) {
      if (!blank() && rows.children.length >= 50) return;
      if (blank()) rows.lastElementChild.remove();
      const row = create({name:button.dataset.hint, stock:button.dataset.product});
      field(row, 'amount').focus();
    } else return;
    changed();
  });
  editor.addEventListener('keydown', event => {
    if (grid && event.key === 'Enter' && event.target.dataset.field === 'name' && !event.ctrlKey) {
      event.preventDefault();
      if (parseEntries(event.target.value).every(Boolean)) expandEntries(event.target, event.target.value);
      else field(event.target.closest('.order-row'), 'amount').focus();
      return;
    }
    if (event.key === 'Enter' && event.target.dataset.field === 'amount' && !event.ctrlKey) {
      event.preventDefault();
      if (grid && !event.shiftKey) form.requestSubmit(form.querySelector('button[value=save]'));
      else if (grid) continueSale();
      else editor.querySelector('[data-add]').click();
    }
    if (grid && event.key === 'Enter' && event.target === payment) {
      event.preventDefault();
      form.requestSubmit(form.querySelector('button[value=save]'));
    }
  });
  const day = form.querySelector('#day');
  day?.addEventListener('input', () => {
    for (const hint of editor.querySelectorAll('[data-hint]')) hint.hidden = hint.dataset.day > day.value;
  });
  update();
  if (grid && !rows.hidden) grid.scrollTop = grid.scrollHeight;
})();
