(() => {
  const panel = document.getElementById('excel-watch');
  if (!panel || panel.dataset.started) return;
  panel.dataset.started = 'true';
  const status = document.getElementById('excel-watch-status');
  const check = document.getElementById('excel-check');
  const directoryCheck = document.getElementById('directory-check');
  const directoryStatus = document.getElementById('directory-status');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
  const params = new URLSearchParams(location.search);
  const currentBook = params.get('book');
  const currentSheet = Number(params.get('sheet') || 0);
  let editing = false;
  document.addEventListener('input', event => {
    if (event.target.closest('#classeur') || event.target.id === 'register-search') editing = true;
  });
  let running = false;
  let timer;
  let lastImport = '';

  function show(items, writable) {
    panel.replaceChildren();
    if (lastImport) {
      const summary = document.createElement('div');
      summary.textContent = lastImport + ' ';
      const refresh = document.createElement('a');
      refresh.href = location.href;
      refresh.textContent = 'Actualiser la page';
      refresh.addEventListener('click', event => {
        event.preventDefault();
        location.reload();
      });
      summary.append(refresh);
      panel.append(summary);
    }
    for (const item of items) {
      const row = document.createElement('div');
      const link = document.createElement('a');
      const review = writable && item.sheet !== null;
      const params = new URLSearchParams({book:item.book, sheet:String(item.sheet ?? 0)});
      link.href = (review ? '/bons/registre/operations?' : '/bons/registre?') + params;
      link.textContent = item.name;
      row.append(link, ' · ' + (item.review || 'Modification Excel à vérifier'));
      panel.append(row);
    }
    panel.hidden = !panel.childElementCount;
  }

  async function scan() {
    if (running || document.hidden || !panel.isConnected) return;
    running = true;
    clearTimeout(timer);
    if (check) check.disabled = true;
    if (directoryCheck) directoryCheck.disabled = true;
    try {
      const response = await fetch('/bons/registre/modifications', {cache:'no-store'});
      if (!response.ok) throw new Error();
      const {changes, folder, writable, states} = await response.json();
      const directory = document.getElementById('register-list');
      if (directory && directory.dataset.folder !== (folder || 'default')) {
        if (directoryStatus) directoryStatus.textContent = 'Dossier modifié dans une autre fenêtre. Actualisez la liste.';
        return;
      }
      const review = [];
      const imported = [];
      const syncedBooks = [];
      let updated = false;
      for (const item of changes) {
        if (writable && folder && item.sheet !== null && csrf) {
          const result = await fetch('/bons/registre/synchroniser', {
            method:'POST',
            body:new URLSearchParams({folder, book:item.book, digest:item.digest, csrf_token:csrf})
          });
          if (!result.ok) throw new Error();
          const outcome = await result.json();
          if (outcome.imported !== undefined) {
            states[item.book] = 'linked';
            if (outcome.imported) {
              syncedBooks.push(item.book);
              imported.push(item.name + ' (' + outcome.imported + ')');
              if (item.book === currentBook && item.sheet === currentSheet) updated = true;
            }
            continue;
          }
          item.review = outcome.review;
        }
        review.push(item);
      }
      const time = new Date().toLocaleTimeString('fr-FR');
      document.dispatchEvent(new CustomEvent('register:states', {detail:{states, imported:syncedBooks}}));
      if (directoryStatus) {
        const values = Object.values(states);
        const waiting = values.filter(value => value === 'pending').length;
        directoryStatus.textContent = [
          'Vérifié à ' + time,
          values.length + ' associé(s)',
          waiting && waiting + ' en attente',
          review.length && review.length + ' à vérifier'
        ].filter(Boolean).join(' · ');
      }
      if (imported.length) lastImport = 'Excel → ERP à ' + time + ' : ' + imported.join(', ');
      show(review, writable);
      if (updated && !editing && document.querySelector('#classeur[open] .register-grid')) {
        const destination = new URL(location.href);
        destination.searchParams.delete('page');
        destination.hash = 'classeur';
        if (destination.search === location.search) location.reload();
        else location.replace(destination);
      }
      if (status) status.textContent = 'Vérifié à ' + time + ' · ' + review.length + ' à contrôler';
    } catch {
      for (const target of [status, directoryStatus]) {
        if (target) target.textContent = 'Vérification Excel indisponible. Nouvelle tentative dans 30 s.';
      }
    } finally {
      running = false;
      if (check) check.disabled = false;
      if (directoryCheck) directoryCheck.disabled = false;
      if (panel.isConnected) timer = setTimeout(scan, 30000);
    }
  }

  check?.addEventListener('click', scan);
  directoryCheck?.addEventListener('click', scan);
  document.addEventListener('visibilitychange', scan);
  window.addEventListener('focus', scan);
  scan();
})();
