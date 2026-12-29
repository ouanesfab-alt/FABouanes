(() => {
  const panel = document.getElementById('excel-watch');
  if (!panel || panel.dataset.started) return;
  panel.dataset.started = 'true';
  const status = document.getElementById('excel-watch-status');
  const workbook = document.getElementById('classeur');
  const directoryStatus = document.getElementById('directory-status');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
  const params = new URLSearchParams(location.search);
  const currentBook = params.get('book');
  const currentSheet = Number(params.get('sheet') || 0);
  let editing = false;
  document.addEventListener('input', event => {
    if (event.target.closest('.transactions-filter-row')) editing = true;
  });
  let running = false;
  let rescan = false;
  let timer;
  let lastImport = '';

  function show(items) {
    panel.replaceChildren();
    if (lastImport) {
      const summary = document.createElement('div');
      summary.textContent = lastImport;
      panel.append(summary);
    }
    for (const item of items) {
      if (workbook?.open && (item.book !== currentBook || workbook.querySelector('[name=revision]'))) continue;
      const row = document.createElement('div');
      if (!workbook?.open || item.sheet !== currentSheet) {
        const link = document.createElement('a');
        const params = new URLSearchParams({book:item.book, sheet:String(item.sheet ?? 0)});
        link.href = '/bons/registre?' + params + '#classeur';
        link.textContent = item.name;
        row.append(link, ' · ');
      }
      row.append(item.review || 'Modification Excel à vérifier');
      panel.append(row);
    }
    panel.hidden = !panel.childElementCount;
  }

  async function scan() {
    if (document.hidden || !panel.isConnected) return;
    if (running) {
      rescan = true;
      return;
    }
    running = true;
    clearTimeout(timer);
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
      const exported = [];
      const syncedBooks = [];
      let updated = false;
      let interrupted = '';
      for (const item of changes) {
        if (writable && folder && (item.sheet !== null || item.retry) && csrf) {
          let outcome;
          try {
            const result = await fetch('/bons/registre/synchroniser', {
              method:'POST',
              body:new URLSearchParams({folder, book:item.book, digest:item.digest || '', retry:item.retry ? '1' : '0', csrf_token:csrf})
            });
            if (!result.ok) {
              if (result.status < 500) {
                interrupted = result.status === 409
                  ? 'Dossier modifié. Actualisez la liste.'
                  : 'Synchronisation interrompue. Vérifiez votre session.';
                break;
              }
              review.push({...item, review:'Synchronisation indisponible. Nouvelle tentative dans 30 s.'});
              continue;
            }
            outcome = await result.json();
          } catch {
            interrupted = 'Connexion interrompue. Nouvelle vérification dans 30 s.';
            break;
          }
          if (outcome.exported) {
            states[item.book] = 'linked';
            syncedBooks.push(item.book);
            exported.push(item.name);
            if (item.book === currentBook) updated = true;
            continue;
          }
          const current = item.book === currentBook && item.sheet === currentSheet;
          if (outcome.imported !== undefined) {
            states[item.book] = 'linked';
            if (current) updated = true;
            if (outcome.imported) {
              syncedBooks.push(item.book);
              imported.push(item.name + ' (' + outcome.imported + ')');
            }
            continue;
          }
          item.review = outcome.review;
          if (current && item.digest && workbook?.dataset.digest && workbook.dataset.digest !== item.digest) {
            updated = true;
          }
        }
        review.push(item);
      }
      const time = new Date().toLocaleTimeString('fr-FR');
      document.dispatchEvent(new CustomEvent('register:states', {detail:{states, imported:syncedBooks}}));
      if (directoryStatus) {
        const values = Object.values(states);
        const waiting = values.filter(value => value === 'pending').length;
        directoryStatus.textContent = [
          'Synchronisation active',
          waiting ? waiting + ' en attente' : '',
          review.length ? review.length + ' à vérifier' : ''
        ].filter(Boolean).join(' · ');
      }
      if (imported.length || exported.length) {
        lastImport = [
          imported.length && 'Excel → ERP à ' + time + ' : ' + imported.join(', '),
          exported.length && 'ERP → Excel à ' + time + ' : ' + exported.join(', ')
        ].filter(Boolean).join(' · ');
      }
      show(review);
      if (interrupted) {
        const notice = document.createElement('div');
        notice.textContent = interrupted;
        panel.append(notice);
        panel.hidden = false;
        for (const target of [status, directoryStatus]) {
          if (target) target.textContent = interrupted;
        }
        return;
      }
      if (imported.length && !editing && document.querySelector('.transactions-table') &&
          !document.querySelector('dialog[open], .modal.show')) {
        location.reload();
      } else if (updated && workbook?.open && !workbook.dataset.dirty && !workbook.dataset.saving) {
        const destination = new URL(location.href);
        destination.searchParams.delete('page');
        destination.searchParams.delete('stale');
        destination.hash = 'classeur';
        if (destination.search === location.search) location.reload();
        else location.replace(destination);
      }
      if (status) status.textContent = states[currentBook] === 'pending' ? 'En attente de la fermeture d’Excel'
        : states[currentBook] === 'review' || !states[currentBook] ? 'Synchronisation en pause' : 'Synchronisation active';
    } catch {
      for (const target of [status, directoryStatus]) {
        if (target) target.textContent = 'Vérification Excel indisponible. Nouvelle tentative dans 30 s.';
      }
    } finally {
      running = false;
      const delay = document.querySelector('#excel-launch-status[data-waiting]') ? 5000 : 30000;
      if (panel.isConnected) timer = setTimeout(scan, rescan ? 0 : delay);
      rescan = false;
    }
  }

  workbook?.addEventListener('close', scan);
  document.addEventListener('register:opened', scan);
  document.addEventListener('register:history-saved', scan);
  document.addEventListener('visibilitychange', scan);
  window.addEventListener('focus', scan);
  scan();
})();
