(() => {
  const editor = document.querySelector('[data-order-editor]');
  if (!editor || editor.dataset.ready) return;
  editor.dataset.ready = '1';
  const form = editor.closest('form');
  const rows = editor.querySelector('[data-rows]');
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
  function update() {
    let cents = 0;
    let kg = 0;
    let complete = true;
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
      const total = number(field(row, 'amount').value);
      const stock = field(row, 'stock');
      const match = names.get(label);
      stock.hidden = !items.length || !label || Boolean(match);
      if (match || !label) stock.value = '';
      const product = match || items.find(item => item.dataset.id === stock.value);
      const info = row.querySelector('[data-info]');
      const unit = field(row, 'unit');
      const rate = product ? number(product.dataset.rate) : 0;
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
        message = (product ? product.value : 'Non associé au stock') + ' · ' + qtyFormat.format(quantity) + ' × ' + unitName +
          ' · ' + money.format(total / quantity) + ' DA/unité · ' + qtyFormat.format(quantity * weight) + ' kg';
        kg += quantity * weight;
      }
      if (conflict || !label || !weight || !(quantity > 0 && total > 0)) complete = false;
      info.textContent = message;
      row.querySelector('[data-remove]').disabled = rows.children.length === 1 && !label && !total;
    });
    editor.querySelector('[data-total]').textContent = money.format(cents / 100) + ' DA';
    editor.querySelector('[data-weight]').textContent = rows.children.length +
      (rows.children.length > 1 ? ' lignes' : ' ligne') + (complete ? ' · ' + qtyFormat.format(kg) + ' kg' : '');
    editor.querySelector('[data-add]').disabled = rows.children.length >= 50;
  }
  function create(values = {}) {
    const row = sample.cloneNode(true);
    for (const input of row.querySelectorAll('[data-field]')) {
      input.value = values[input.dataset.field] || (input.dataset.field === 'qty' ? '1' : '');
    }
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
    error.textContent = '';
    update();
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
    if (event.target.dataset.field === 'name') field(event.target.closest('.order-row'),'stock').value = '';
    changed();
  });
  editor.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-add')) {
      if (rows.children.length < 50) field(create(), 'name').focus();
    } else if (button.hasAttribute('data-remove')) {
      button.closest('.order-row').remove();
      if (!rows.children.length) create();
      field(rows.lastElementChild, 'name').focus();
    } else if (button.hasAttribute('data-parse')) {
      const area = editor.querySelector('[data-paste]');
      const entries = area.value.trim().split(/\s*(?:\+|\bet\b|\n)\s*/i).map(part => {
        const parts = part.match(/^(.+?)(?:\s*[:=]\s*|\s+)((?:\d{1,3}(?:[ \u202f]\d{3}){1,3}|\d{1,12})(?:[.,]\d{1,2})?)\s*(?:da)?$/i);
        if (!parts) return null;
        const parsed = parseLabel(parts[1]);
        if (!parsed) return null;
        return {...parsed, name:parsed.bagsOnly ? parts[1] : parsed.name, amount:parts[2]};
      });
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
    if (event.key === 'Enter' && event.target.dataset.field === 'amount' && !event.ctrlKey) {
      event.preventDefault();
      editor.querySelector('[data-add]').click();
    }
  });
  const day = form.querySelector('#day');
  day?.addEventListener('input', () => {
    for (const hint of editor.querySelectorAll('[data-hint]')) hint.hidden = hint.dataset.day > day.value;
  });
  update();
})();
