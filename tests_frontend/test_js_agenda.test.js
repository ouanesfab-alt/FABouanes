import assert from 'node:assert/strict';
import test from 'node:test';

import {
  addDaysISO,
  addMonths,
  buildAgendaCSV,
  buildAgendaICS,
  computeAgendaStats,
  escapeHTML,
  expandRecurringEvents,
  filterEvents,
  formatDateISO,
  formatDateLongFR,
  formatDateShortFR,
  formatEndTime,
  formatMonthYearFR,
  formatTaskDueBadge,
  getMonthGridDays,
  getTaskLists,
  getTodayISO,
  getWeekDays,
  groupEventsByDate,
  initAgendaApp,
  layoutDayTimedEvents,
  normalizeColor,
  normalizeEvent,
  parseDateISO,
  parseICS,
  sortEvents,
  sortTasks,
  timeToMinutes,
} from '../static/js/modules/agenda.js';

test('date, time, and overlap layout helpers', () => {
  assert.equal(formatDateISO(2026, 0, 5), '2026-01-05');
  assert.equal(parseDateISO('2024-02-29')?.day, 29);
  assert.equal(parseDateISO('2026-02-29'), null);
  assert.equal(parseDateISO(null), null);
  assert.equal(getTodayISO(new Date(2026, 11, 27)), '2026-12-27');
  assert.equal(addDaysISO('2026-12-31', 1), '2027-01-01');
  assert.deepEqual(addMonths(2026, 11, 1), { year: 2027, monthIndex: 0 });
  assert.equal(getMonthGridDays(2026, 11).length, 42);
  assert.equal(getWeekDays('2026-12-27')[0].iso, '2026-12-21');
  assert.equal(formatMonthYearFR(2026, 11), 'Décembre 2026');
  assert.equal(formatDateLongFR('2026-12-27'), 'Dimanche 27 décembre 2026');
  assert.equal(formatDateShortFR('2026-12-27'), '27/12/2026');
  assert.equal(timeToMinutes('09:30'), 570);
  assert.equal(timeToMinutes('25:00'), null);
  assert.equal(formatEndTime('09:30', 90), '11:00');
  assert.equal(formatEndTime('bad', 60), '');

  // Overlapping timed events split cleanly into 2 columns; separate event gets full width
  const laid = layoutDayTimedEvents([
    normalizeEvent({ id: 'a', date: '2026-12-28', time: '09:00', duration: 60 }),
    normalizeEvent({ id: 'b', date: '2026-12-28', time: '09:30', duration: 60 }),
    normalizeEvent({ id: 'c', date: '2026-12-28', time: '14:00', duration: 30 }),
  ]);
  assert.equal(laid[0].totalCols, 2);
  assert.equal(laid[1].totalCols, 2);
  assert.notEqual(laid[0].col, laid[1].col);
  assert.equal(laid[2].totalCols, 1);
});

test('normalization, recurrence projection, filters, stats, CSV and ICS round-trip', () => {
  assert.equal(normalizeColor('gray'), 'black');
  assert.equal(normalizeColor('invalid'), 'blue');
  assert.equal(escapeHTML('<b>"x"</b>'), '&lt;b&gt;&quot;x&quot;&lt;/b&gt;');

  const events = [
    normalizeEvent({ id: 'd', title: 'Daily', date: '2026-01-01', time: '08:00', duration: 30, recurrence: 'daily', category: 'rappel' }),
    normalizeEvent({ id: 'w', title: 'Weekly', date: '2026-12-01', time: '10:00', duration: 60, recurrence: 'weekly', category: 'livraison', location: 'Dépôt' }),
    normalizeEvent({ id: 'm', title: 'Monthly', date: '2026-01-31', all_day: true, recurrence: 'monthly', category: 'paiement' }),
    normalizeEvent({ id: 'y', title: 'Yearly', date: '2024-02-29', all_day: true, recurrence: 'yearly', category: 'client' }),
    normalizeEvent({ id: 'late', title: '=BAD', date: '2026-12-20', all_day: true, category: 'urgent' }),
    normalizeEvent({ id: 'done', title: 'Fini', date: '2026-12-22', all_day: true, done: true, category: 'general' }),
  ];

  assert.equal(expandRecurringEvents([events[0]], '2026-01-01', '2026-01-03').length, 3);
  assert.equal(expandRecurringEvents([events[1]], '2026-12-01', '2026-12-31').length, 5);
  assert.equal(expandRecurringEvents([events[2]], '2026-02-01', '2026-02-28').some((e) => e.date === '2026-02-28' && e.isVirtual), true);
  assert.equal(expandRecurringEvents([events[3]], '2025-02-01', '2025-02-28').some((e) => e.date === '2025-02-28' && e.isVirtual), true);

  const stats = computeAgendaStats(events, '2026-12-27');
  assert.equal(stats.done, 1);
  assert.equal(stats.overdue, 5);

  const sorted = sortEvents(events);
  assert.equal(sorted[0].date, '2024-02-29');
  assert.equal(groupEventsByDate(events).get('2026-12-01').length, 1);

  const filteredCats = filterEvents(events, { enabledCategories: new Set(['livraison']), query: 'dépôt' }, '2026-12-27');
  assert.equal(filteredCats.length, 1);
  assert.equal(filterEvents(events, { status: 'done' }, '2026-12-27').length, 1);
  assert.equal(filterEvents(events, { status: 'overdue' }, '2026-12-27').length, 5);

  const csv = buildAgendaCSV(events);
  assert.ok(csv.startsWith('\ufeff'));
  assert.ok(csv.includes('"\'=BAD"'));

  const ics = buildAgendaICS([events[1], events[2]]);
  assert.ok(ics.includes('DTEND:20261201T110000'));
  assert.ok(ics.includes('LOCATION:Dépôt'));
  assert.ok(ics.includes('RRULE:FREQ=WEEKLY'));
  const parsed = parseICS(ics);
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].duration, 60);
  assert.equal(parsed[0].location, 'Dépôt');
  assert.equal(parsed[1].all_day, true);
});

test('initAgendaApp drives Google Calendar views, popover, CRUD, move, duplicate, and ICS import', async () => {
  const docListeners = new Map();
  const makeEl = (id = '', extra = {}) => {
    const listeners = new Map();
    const classSet = new Set();
    return {
      id, value: '', textContent: '', innerHTML: '', hidden: false, disabled: false, checked: false,
      scrollTop: 0, dataset: { ...(extra.dataset || {}) }, style: {},
      classList: {
        toggle: (c, f) => (f === undefined ? (classSet.has(c) ? classSet.delete(c) : classSet.add(c)) : (f ? classSet.add(c) : classSet.delete(c))),
        add: (c) => classSet.add(c),
        remove: (c) => classSet.delete(c),
        contains: (c) => classSet.has(c),
      },
      setAttribute() {}, focus() {}, click() {}, remove() {}, appendChild() {},
      closest() { return null; }, querySelectorAll() { return []; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      dispatch(t, evt = {}) { (listeners.get(t) || []).forEach((fn) => fn({ preventDefault() {}, target: { closest: () => null }, ...evt })); },
    };
  };

  const ids = [
    'gcalShell', 'gcalSidebar', 'gcalPeriodTitle', 'gcalMiniTitle', 'gcalMiniGrid', 'gcalMyCalendars',
    'gcalSearchInput', 'gcalViewSelect', 'gcalStage', 'gcalTimeView', 'gcalMonthView', 'gcalScheduleView',
    'gcalPopover', 'gcalPopoverBar', 'gcalPopoverTitle', 'gcalPopoverWhen', 'gcalPopoverMeta',
    'gcalPopoverLocation', 'gcalPopoverDesc', 'gcalPopoverDoneBtn', 'gcalEventModal', 'gcalModalTitle',
    'gcalEventForm', 'gcalFormError', 'gcalTitleInput', 'gcalAllDayInput', 'gcalDateInput', 'gcalTimeInput',
    'gcalDurationInput', 'gcalTimeFields', 'gcalLocationInput', 'gcalCategoryInput', 'gcalPriorityInput',
    'gcalRecurrenceInput', 'gcalPinnedInput', 'gcalDoneInput', 'gcalContentInput', 'gcalSaveBtn',
    'gcalDeleteBtn', 'gcalDeleteModal', 'gcalDeleteTargetTitle', 'gcalConfirmDeleteBtn', 'gcalPrintArea',
    'gcalPrintTitle', 'gcalPrintBody', 'gcalMenuToggle', 'gcalCreateBtn', 'gcalTodayBtn', 'gcalPrevBtn',
    'gcalNextBtn', 'gcalMiniPrev', 'gcalMiniNext', 'gcalPopoverClose', 'gcalPopoverEditBtn',
    'gcalPopoverDupBtn', 'gcalPopoverDelBtn', 'gcalExportIcsBtn', 'gcalExportCsvBtn', 'gcalImportIcsBtn',
    'gcalImportIcsInput', 'gcalPrintBtn', 'gcalStatToday', 'gcalStatOverdue', 'gcalStatUpcoming', 'gcalStatDone',
  ];
  const elements = new Map(ids.map((id) => [id, makeEl(id)]));
  ['gcalPopover', 'gcalEventModal', 'gcalDeleteModal', 'gcalFormError'].forEach((id) => { elements.get(id).hidden = true; });
  const colorDots = ['blue', 'mint'].map((c) => makeEl('', { dataset: { color: c } }));

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  const urls = [];
  let seq = 1;

  URL.createObjectURL = () => 'blob:mock';
  URL.revokeObjectURL = () => {};
  globalThis.document = {
    body: makeEl('body'),
    createElement: () => makeEl('a'),
    getElementById: (id) => elements.get(id) || null,
    querySelector: (s) => (s === '.gcal-color-dot.active' ? colorDots[0] : null),
    querySelectorAll: (s) => (s === '.gcal-color-dot' ? colorDots : []),
    addEventListener(t, fn) { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
  };
  globalThis.window = { innerWidth: 1280, showToast() {}, print() {} };
  globalThis.fetch = async (url, opts) => {
    urls.push(url);
    if (url === '/agenda/api/delete') return { ok: true, json: async () => ({ success: true }) };
    const reqId = opts?.body?.get ? opts.body.get('id') : null;
    const id = url === '/agenda/api/create' ? `ev${seq++}` : (reqId || 'ev1');
    return {
      ok: true,
      json: async () => ({
        success: true,
        event: {
          id, title: 'RDV Test', date: '2026-12-28', time: '09:00', duration: 60, all_day: false,
          location: 'Bureau', category: 'client', priority: 'normal', recurrence: 'none', color: 'blue', done: false,
        },
      }),
    };
  };

  try {
    const app = initAgendaApp({ initialEvents: [], todayISO: '2026-12-27', csrfToken: 't' });
    assert.equal(app.state.view, 'week');
    app.setView('day');
    app.setView('month');
    app.setView('schedule');
    app.setView('week');
    app.goToday();

    // Validation blocks empty title
    app.openEditor(null, { date: '2026-12-28', time: '09:00' });
    await app.saveEditor();
    assert.equal(elements.get('gcalFormError').hidden, false);
    assert.equal(urls.length, 0);

    // Create, popover, toggle, duplicate, move, import ICS, delete
    elements.get('gcalTitleInput').value = 'RDV Test';
    await app.saveEditor();
    assert.equal(urls[0], '/agenda/api/create');
    assert.equal(app.state.events.length, 1);

    app.openPopover('ev1');
    assert.equal(elements.get('gcalPopover').hidden, false);
    await app.toggleDone('ev1');
    await app.duplicateEvent('ev1');
    assert.equal(app.state.events.length, 2);
    assert.equal(await app.moveEvent('ev1', '2026-12-29', '11:00'), true);
    assert.equal(await app.importICSFile({ text: async () => 'BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:20261230T080000\r\nSUMMARY:Import\r\nEND:VEVENT\r\nEND:VCALENDAR' }), 1);

    elements.get('gcalExportIcsBtn').dispatch('click');
    elements.get('gcalExportCsvBtn').dispatch('click');
    elements.get('gcalPrintBtn').dispatch('click');
    elements.get('gcalMenuToggle').dispatch('click');
    elements.get('gcalMiniPrev').dispatch('click');
    elements.get('gcalMiniNext').dispatch('click');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'm', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.view, 'month');

    // Exercise additional Google Calendar keyboard shortcuts, edit/delete, popover & delegation
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'd', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.view, 'day');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'a', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.view, 'schedule');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'w', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.view, 'week');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'j', target: { tagName: 'BODY' }, preventDefault() {} }));
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'k', target: { tagName: 'BODY' }, preventDefault() {} }));
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 't', target: { tagName: 'BODY' }, preventDefault() {} }));
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'c', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(elements.get('gcalEventModal').hidden, false);
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(elements.get('gcalEventModal').hidden, true);

    // Edit existing, switch all-day, save, open popover, confirm delete
    app.openEditor(app.state.events[0]);
    elements.get('gcalAllDayInput').checked = true;
    elements.get('gcalAllDayInput').dispatch('change');
    await app.saveEditor();
    app.openPopover('ev1');
    elements.get('gcalPopoverEditBtn').dispatch('click');
    elements.get('gcalDeleteBtn').dispatch('click');
    assert.equal(elements.get('gcalDeleteModal').hidden, false);
    await new Promise((r) => { elements.get('gcalConfirmDeleteBtn').dispatch('click'); setTimeout(r, 20); });
    assert.equal(app.state.events.some((e) => e.id === 'ev1'), false);

    // Delegated stage clicks: event, jump-day, empty slot, toggle-done
    elements.get('gcalStage').dispatch('click', { target: { closest: (s) => (s === '[data-slot-date]' ? { dataset: { slotDate: '2026-12-28', slotHour: '14' } } : null) } });
    assert.equal(elements.get('gcalTimeInput').value, '14:00');
    elements.get('gcalStage').dispatch('click', { target: { closest: (s) => (s === '[data-jump-day]' ? { dataset: { jumpDay: '2026-12-28' } } : null) } });
    assert.equal(app.state.view, 'day');
    elements.get('gcalMyCalendars').dispatch('change', { target: { closest: (s) => (s === '[data-cal-cat]' ? { checked: false, dataset: { calCat: 'client' } } : null) } });
    assert.equal(app.state.filters.enabledCategories.has('client'), false);
    elements.get('gcalSearchInput').value = 'rdv';
    elements.get('gcalSearchInput').dispatch('input');
    colorDots[1].dispatch('click');
    elements.get('gcalTodayBtn').dispatch('click');
    elements.get('gcalPrevBtn').dispatch('click');
    elements.get('gcalNextBtn').dispatch('click');
    elements.get('gcalMiniGrid').dispatch('click', { target: { closest: (s) => (s === '[data-mini-date]' ? { dataset: { miniDate: '2026-12-28' } } : null) } });

    // Exercise drag-and-drop, popover buttons, status filter, view select, Escape/Ctrl+S, and error guards
    const dragPayload = new Map();
    const dropTarget = makeEl('', { dataset: { dropDate: '2026-12-31', dropTime: '15:00' } });
    elements.get('gcalStage').dispatch('dragstart', {
      target: { closest: (s) => (s === '[data-drag-id]' ? { dataset: { dragId: 'ev2' } } : null) },
      dataTransfer: { setData: (k, v) => dragPayload.set(k, v), effectAllowed: '' },
    });
    elements.get('gcalStage').dispatch('dragover', { target: { closest: (s) => (s === '[data-drop-date]' ? dropTarget : null) } });
    elements.get('gcalStage').dispatch('dragleave', { target: { closest: (s) => (s === '[data-drop-date]' ? dropTarget : null) } });
    elements.get('gcalStage').dispatch('drop', {
      target: { closest: (s) => (s === '[data-drop-date]' ? dropTarget : null) },
      dataTransfer: { getData: (k) => dragPayload.get(k) || '' },
    });
    await new Promise((r) => setTimeout(r, 15));

    // Re-check client filter, exercise viewSelect & popover close/done/dup/del
    elements.get('gcalMyCalendars').dispatch('change', { target: { closest: (s) => (s === '[data-cal-cat]' ? { checked: true, dataset: { calCat: 'client' } } : null) } });
    elements.get('gcalViewSelect').value = 'schedule';
    elements.get('gcalViewSelect').dispatch('change');
    app.closeEditor();
    elements.get('gcalStage').dispatch('click', { target: { closest: (s) => (s === '[data-event-id]' ? { dataset: { eventId: 'ev2' } } : null) } });
    assert.equal(elements.get('gcalPopover').hidden, false);
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(elements.get('gcalPopover').hidden, true);
    app.openPopover('ev2');
    elements.get('gcalPopoverDoneBtn').dispatch('click');
    app.openPopover('ev2');
    elements.get('gcalPopoverDupBtn').dispatch('click');
    app.openPopover('ev2');
    elements.get('gcalPopoverDelBtn').dispatch('click');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(elements.get('gcalDeleteModal').hidden, true);
    elements.get('gcalPopoverClose').dispatch('click');

    // Ctrl+S inside editor modal & keyboard ignored inside INPUT
    app.openEditor(null, { date: '2026-12-28', time: '' });
    elements.get('gcalTitleInput').value = 'CtrlS Test';
    (docListeners.get('keydown') || []).forEach((fn) => fn({ ctrlKey: true, key: 's', target: { tagName: 'INPUT' }, preventDefault() {} }));
    await new Promise((r) => setTimeout(r, 15));
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'm', target: { tagName: 'INPUT' }, preventDefault() {} }));

    // Empty & invalid date validation + ICS empty file + failed fetch guard
    assert.equal(await app.importICSFile({ text: async () => 'NO EVENTS' }), 0);
    assert.equal(await app.moveEvent('', '2026-12-28'), false);
    assert.equal(await app.moveEvent('ev2', '2026-12-29', null, true), true);
    const savedFetch = globalThis.fetch;
    globalThis.fetch = async () => ({ ok: false, status: 500, json: async () => ({ success: false, error: 'Err' }) });
    app.openEditor(null, { date: '2026-12-28', time: '09:00' });
    elements.get('gcalTitleInput').value = 'Fail';
    await app.saveEditor();
    assert.equal(elements.get('gcalFormError').hidden, false);
    app.closeEditor();
    globalThis.fetch = async () => { throw new Error('offline'); };
    assert.equal(await app.moveEvent('ev2', '2026-12-30'), false);
    globalThis.fetch = savedFetch;

    // Schedule empty state print & invalid date guard
    app.state.events = [];
    elements.get('gcalPrintBtn').dispatch('click');
    app.openEditor(null, { date: 'bad-date', time: '09:00' });
    elements.get('gcalTitleInput').value = 'Bad';
    elements.get('gcalDateInput').value = 'bad';
    await app.saveEditor();
    assert.equal(elements.get('gcalFormError').hidden, false);
  } finally {
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
  }
});

test('agenda.js covers edge branches: recurrence, column reuse, ICS variants, mobile drawer, checkbox shortcuts and error paths', async () => {
  // Invalid date / helper fallbacks
  assert.equal(addDaysISO('bad', 3), '');
  assert.equal(formatDateLongFR('bad'), '');
  assert.equal(formatDateShortFR('bad'), '');
  assert.equal(timeToMinutes('bad'), null);
  assert.equal(timeToMinutes(''), null);
  assert.equal(getWeekDays('bad').length, 0);

  // Unknown recurrence & invalid expansion range
  const rawUnknown = normalizeEvent({ id: 'u1', title: 'Unknown', date: '2026-12-28', recurrence: 'decade' });
  assert.equal(rawUnknown.recurrence, 'none');
  assert.equal(expandRecurringEvents([rawUnknown], 'bad', '2026-12-31').length, 1);
  assert.equal(expandRecurringEvents([{ ...rawUnknown, recurrence: 'weird' }], '2026-12-01', '2027-01-10').length, 1);
  assert.equal(expandRecurringEvents([normalizeEvent({ id: 'f1', title: 'Future', date: '2027-05-01', recurrence: 'daily' })], '2026-12-01', '2026-12-31').length, 0);

  // 3 timed events: A (09:00-10:00) overlaps B (09:15-11:00), C (10:00-11:00) reuses A's freed column 0
  const reused = layoutDayTimedEvents([
    normalizeEvent({ id: 'a', date: '2026-12-28', time: '09:00', duration: 60 }),
    normalizeEvent({ id: 'b', date: '2026-12-28', time: '09:15', duration: 105 }),
    normalizeEvent({ id: 'c', date: '2026-12-28', time: '10:00', duration: 60 }),
    normalizeEvent({ id: 'all', date: '2026-12-28', all_day: true }),
  ]);
  assert.equal(reused.length, 3);
  assert.equal(reused.find((x) => x.event.id === 'c').col, 0);
  assert.equal(reused.find((x) => x.event.id === 'c').totalCols, 2);

  // Filter status variants & stats for today / upcoming / overdue / done / undated
  const mix = [
    normalizeEvent({ id: '1', title: 'Today', date: '2026-12-27', all_day: true }),
    normalizeEvent({ id: '2', title: 'Late', date: '2026-12-20', all_day: true }),
    normalizeEvent({ id: '3', title: 'Soon', date: '2026-12-30', all_day: true }),
    normalizeEvent({ id: '4', title: 'Done', date: '2026-12-21', all_day: true, done: true }),
    normalizeEvent({ id: '5', title: 'Undated', date: '', all_day: true }),
  ];
  assert.equal(filterEvents(mix, { status: 'todo' }, '2026-12-27').length, 4);
  assert.equal(filterEvents(mix, { status: 'today' }, '2026-12-27').length, 1);
  assert.equal(filterEvents(mix, { status: 'upcoming' }, '2026-12-27').length, 1);
  assert.equal(filterEvents(mix, { status: 'overdue' }, '2026-12-27').length, 1);
  assert.equal(filterEvents(mix, { status: 'done' }, '2026-12-27').length, 1);
  const st = computeAgendaStats(mix, '2026-12-27');
  assert.equal(st.today, 1);
  assert.equal(st.overdue, 1);
  assert.equal(st.upcoming, 1);
  assert.equal(st.done, 1);

  // ICS parsing variants: folded lines, VALUE=DATE, escaped text, DAILY/MONTHLY/YEARLY, missing summary
  const trickyIcs = [
    'BEGIN:VCALENDAR',
    'BEGIN:VEVENT',
    'DTSTART;VALUE=DATE:20261229',
    'SUMMARY:Livraison\\, Nord\\; Lot',
    'DESCRIPTION:Ligne 1\\n',
    ' Ligne 2',
    'LOCATION:Entrepôt\\, Est',
    'RRULE:FREQ=DAILY',
    'END:VEVENT',
    'BEGIN:VEVENT',
    'DTSTART:20261230T090000Z',
    'DTEND:20261230T103000Z',
    'RRULE:FREQ=MONTHLY',
    'END:VEVENT',
    'BEGIN:VEVENT',
    'DTSTART:20261231T120000',
    'SUMMARY:Annuel',
    'RRULE:FREQ=YEARLY',
    'END:VEVENT',
    'BEGIN:VEVENT',
    'SUMMARY:Sans date',
    'END:VEVENT',
    'END:VCALENDAR',
  ].join('\r\n');
  const parsedTricky = parseICS(trickyIcs);
  assert.equal(parsedTricky.length, 3);
  assert.equal(parsedTricky[0].all_day, true);
  assert.equal(parsedTricky[0].title, 'Livraison, Nord; Lot');
  assert.equal(parsedTricky[0].location, 'Entrepôt, Est');
  assert.equal(parsedTricky[0].recurrence, 'daily');
  assert.equal(parsedTricky[1].duration, 90);
  assert.equal(parsedTricky[1].recurrence, 'monthly');
  assert.equal(parsedTricky[2].recurrence, 'yearly');

  // DOM edge branches: status filter btns, view btns, all-day chips, auto-scroll, mobile drawer, checkbox shortcuts, errors
  const docListeners = new Map();
  const makeEl = (id = '', extra = {}) => {
    const listeners = new Map();
    const classSet = new Set();
    const attrs = new Map();
    return {
      id, value: '', textContent: '', innerHTML: '', hidden: false, disabled: false, checked: false,
      scrollTop: 0, files: [], dataset: { ...(extra.dataset || {}) }, style: {},
      classList: {
        toggle: (c, f) => (f === undefined ? (classSet.has(c) ? classSet.delete(c) : classSet.add(c)) : (f ? classSet.add(c) : classSet.delete(c))),
        add: (c) => classSet.add(c),
        remove: (c) => classSet.delete(c),
        contains: (c) => classSet.has(c),
      },
      setAttribute(k, v) { attrs.set(k, v); },
      getAttribute(k) { return attrs.get(k); },
      focus() {}, click() {}, remove() {}, appendChild() {},
      closest() { return null; }, querySelectorAll() { return []; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      dispatch(t, evt = {}) { return (listeners.get(t) || []).map((fn) => fn({ preventDefault() {}, target: { closest: () => null }, ...evt })); },
    };
  };

  const ids = [
    'gcalShell', 'gcalSidebar', 'gcalPeriodTitle', 'gcalMiniTitle', 'gcalMiniGrid', 'gcalMyCalendars',
    'gcalSearchInput', 'gcalViewSelect', 'gcalStage', 'gcalTimeView', 'gcalMonthView', 'gcalScheduleView',
    'gcalTimeScroll', 'gcalPopover', 'gcalPopoverBar', 'gcalPopoverTitle', 'gcalPopoverWhen', 'gcalPopoverMeta',
    'gcalPopoverLocation', 'gcalPopoverDesc', 'gcalPopoverDoneBtn', 'gcalEventModal', 'gcalModalTitle',
    'gcalEventForm', 'gcalFormError', 'gcalTitleInput', 'gcalAllDayInput', 'gcalDateInput', 'gcalTimeInput',
    'gcalDurationInput', 'gcalTimeFields', 'gcalLocationInput', 'gcalCategoryInput', 'gcalPriorityInput',
    'gcalRecurrenceInput', 'gcalPinnedInput', 'gcalDoneInput', 'gcalContentInput', 'gcalSaveBtn',
    'gcalDeleteBtn', 'gcalDeleteModal', 'gcalDeleteTargetTitle', 'gcalConfirmDeleteBtn', 'gcalPrintArea',
    'gcalPrintTitle', 'gcalPrintBody', 'gcalMenuToggle', 'gcalCreateBtn', 'gcalTodayBtn', 'gcalPrevBtn',
    'gcalNextBtn', 'gcalMiniPrev', 'gcalMiniNext', 'gcalPopoverClose', 'gcalPopoverEditBtn',
    'gcalPopoverDupBtn', 'gcalPopoverDelBtn', 'gcalExportIcsBtn', 'gcalExportCsvBtn', 'gcalImportIcsBtn',
    'gcalImportIcsInput', 'gcalPrintBtn', 'gcalStatToday', 'gcalStatOverdue', 'gcalStatUpcoming', 'gcalStatDone',
  ];
  const elements = new Map(ids.map((id) => [id, makeEl(id)]));
  ['gcalPopover', 'gcalEventModal', 'gcalDeleteModal', 'gcalFormError'].forEach((id) => { elements.get(id).hidden = true; });
  const statusBtns = ['today', 'overdue'].map((s) => makeEl('', { dataset: { statusFilter: s } }));
  const viewBtns = ['day', 'week', 'month'].map((v) => makeEl('', { dataset: { viewBtn: v } }));

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  const toasts = [];
  let fetchMode = 'ok';

  globalThis.document = {
    body: makeEl('body'),
    createElement: () => makeEl('a'),
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null,
    querySelectorAll: (s) => {
      if (s === '[data-status-filter]') return statusBtns;
      if (s === '[data-view-btn]') return viewBtns;
      return [];
    },
    addEventListener(t, fn) { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
  };
  globalThis.window = { innerWidth: 390, showToast: (m, t) => toasts.push({ m, t }), print() {} };
  globalThis.fetch = async (url, opts) => {
    if (fetchMode === 'throw') throw new Error('network down');
    if (fetchMode === 'http500') return { ok: false, status: 500, json: async () => ({ success: false }) };
    const reqId = opts?.body?.get ? (opts.body.get('id') || 'evx') : 'evx';
    return { ok: true, json: async () => ({ success: true, event: { id: reqId, title: 'OK', date: '2026-12-27', time: '09:00', duration: 60 } }) };
  };

  try {
    const seed = [
      { id: 'ad1', title: 'Férié', date: '2026-12-27', all_day: true, color: 'orange', category: 'urgent' },
      { id: 't1', title: 'Matin 1', date: '2026-12-27', time: '09:00', duration: 90, location: 'Bureau', recurrence: 'weekly', category: 'client' },
      { id: 't2', title: 'Matin 2', date: '2026-12-27', time: '09:30', duration: 60, category: 'client' },
      { id: 't3', title: 'Aprem', date: '2026-12-27', time: '14:00', duration: 30, done: true, category: 'client' },
    ];
    const app = initAgendaApp({ initialEvents: seed, todayISO: '2026-12-27', csrfToken: 'c' });

    // Auto-scroll set (HOUR_HEIGHT_PX = 48 → 7.5 * 48 = 360) & all-day chip / location rendered
    assert.equal(elements.get('gcalTimeScroll').scrollTop, 7.5 * 48);
    assert.ok(elements.get('gcalTimeView').innerHTML.includes('gcal-allday-chip'));
    assert.ok(elements.get('gcalTimeView').innerHTML.includes('Bureau'));

    // Month view renders +1 de plus for 4 events on same day
    viewBtns[2].dispatch('click');
    assert.equal(app.state.view, 'month');
    assert.ok(elements.get('gcalMonthView').innerHTML.includes('+1 de plus'));

    // Status filter toggle on/off & viewBtn day/week navigation
    statusBtns[0].dispatch('click');
    assert.equal(app.state.filters.status, 'today');
    assert.equal(app.state.view, 'schedule');
    statusBtns[0].dispatch('click');
    assert.equal(app.state.filters.status, 'all');
    viewBtns[0].dispatch('click');
    elements.get('gcalPrevBtn').dispatch('click');
    elements.get('gcalNextBtn').dispatch('click');
    viewBtns[1].dispatch('click');
    elements.get('gcalPrevBtn').dispatch('click');
    elements.get('gcalNextBtn').dispatch('click');
    viewBtns[2].dispatch('click');
    elements.get('gcalPrevBtn').dispatch('click');
    elements.get('gcalNextBtn').dispatch('click');

    // Keyboard shortcuts STILL work when focus is on a checkbox ("Mes agendas")
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'w', target: { tagName: 'INPUT', type: 'checkbox' }, preventDefault() {} }));
    assert.equal(app.state.view, 'week');
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'm', target: { tagName: 'INPUT', type: 'checkbox' }, preventDefault() {} }));
    assert.equal(app.state.view, 'month');

    // Mobile drawer: openEditor auto-closes sidebar; Escape closes sidebar when no modal open
    app.state.sidebarOpen = true;
    app.openEditor(null, { date: '2026-12-27', time: '08:00' });
    assert.equal(app.state.sidebarOpen, false);
    app.closeEditor();
    app.state.sidebarOpen = true;
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.sidebarOpen, false);

    // Stage toggle-done click & form submit listener & invalid time validation
    elements.get('gcalStage').dispatch('click', { target: { closest: (s) => (s === '[data-toggle-done]' ? { dataset: { toggleDone: 't1' } } : null) } });
    app.openEditor(null, { date: '2026-12-27', time: '09:00' });
    elements.get('gcalTitleInput').value = 'Invalid Time';
    elements.get('gcalTimeInput').value = '25:99';
    elements.get('gcalEventForm').dispatch('submit');
    assert.equal(elements.get('gcalFormError').hidden, false);

    // Popover missing id + all-day popover
    app.openPopover('nonexistent');
    assert.equal(elements.get('gcalPopover').hidden, true);
    app.openPopover('ad1');
    assert.equal(elements.get('gcalPopover').hidden, false);
    app.closePopover();

    // Import input change handler with empty & valid file
    elements.get('gcalImportIcsBtn').dispatch('click');
    elements.get('gcalImportIcsInput').files = [{ text: async () => 'BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:20261229T100000\r\nSUMMARY:Imp2\r\nEND:VEVENT\r\nEND:VCALENDAR' }];
    await Promise.all(elements.get('gcalImportIcsInput').dispatch('change'));
    assert.equal(elements.get('gcalImportIcsInput').value, '');

    // Error paths: saveEditor, toggleDone, duplicateEvent, confirmDelete on HTTP 500 and network throw
    for (const mode of ['http500', 'throw']) {
      fetchMode = mode;
      app.openEditor(null, { date: '2026-12-27', time: '10:00' });
      elements.get('gcalTitleInput').value = 'Err';
      elements.get('gcalTimeInput').value = '10:00';
      await app.saveEditor();
      assert.equal(elements.get('gcalFormError').hidden, false);
      app.closeEditor();

      await app.toggleDone('t1');
      await app.duplicateEvent('t1');
      app.openPopover('t1');
      elements.get('gcalPopoverDelBtn').dispatch('click');
      await new Promise((r) => { elements.get('gcalConfirmDeleteBtn').dispatch('click'); setTimeout(r, 15); });
    }
    assert.ok(toasts.length >= 4);

    // Print with content & location & empty description
    elements.get('gcalPrintBtn').dispatch('click');
    assert.ok(elements.get('gcalPrintBody').innerHTML.includes('Férié'));

    // Unknown ids are no-ops
    await app.toggleDone('missing');
    await app.duplicateEvent('missing');
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
  }
});

test('Google Tasks helpers, VTODO ICS round-trip, side panel, board, subtasks, stars and modal kind switch', async () => {
  const t1 = normalizeEvent({
    id: 'tk1', kind: 'task', title: 'Rappeler Amine', date: '2026-12-20',
    task_list: 'Clients', starred: true, priority: 'high',
    subtasks: [{ id: 's1', title: 'Préparer devis', done: false }, { title: 'Envoyer PDF', done: true }, { title: '   ' }],
  });
  const t2 = normalizeEvent({ id: 'tk2', kind: 'task', title: 'Commander sacs', date: '2026-12-27', time: '14:00', all_day: false, task_list: 'Achats' });
  const t3 = normalizeEvent({ id: 'tk3', kind: 'task', title: 'Inventaire', date: '2026-12-28', task_list: 'Mes tâches' });
  const t4 = normalizeEvent({ id: 'tk4', kind: 'task', title: 'Archivé', date: '2026-12-26', done: true });

  assert.equal(t1.subtasks.length, 2);
  assert.deepEqual(getTaskLists([t1, t2, t3], ['Livraisons']), ['Mes tâches', 'Livraisons', 'Clients', 'Achats']);
  assert.equal(sortTasks([t3, t1, t2, t4], 'starred')[0].id, 'tk1');
  assert.equal(sortTasks([t3, t1, t2], 'title')[0].id, 'tk2');
  assert.equal(sortTasks([t3, t2, t1], 'priority')[0].id, 'tk1');
  assert.equal(formatTaskDueBadge(t1, '2026-12-27').cls, 'is-overdue');
  assert.equal(formatTaskDueBadge(t2, '2026-12-27').cls, 'is-today');
  assert.ok(formatTaskDueBadge(t3, '2026-12-27').label.startsWith('Demain'));
  assert.equal(formatTaskDueBadge(normalizeEvent({ id: 'nd', kind: 'task' }), '2026-12-27'), null);
  assert.ok(formatTaskDueBadge(normalizeEvent({ id: 'fu', kind: 'task', date: '2027-01-10' }), '2026-12-27').label.includes('10/01/2027'));

  // Search matches subtask title & showTasks hides tasks from calendar grid
  assert.equal(filterEvents([t1, t2], { query: 'préparer devis' }, '2026-12-27').length, 1);
  assert.equal(filterEvents([t1, t2], { showTasks: false }, '2026-12-27').length, 0);

  const stats = computeAgendaStats([t1, t2, t3, t4, normalizeEvent({ id: 'e1', kind: 'event', date: '2026-12-27' })], '2026-12-27');
  assert.equal(stats.eventsTotal, 1);
  assert.equal(stats.tasksOpen, 3);
  assert.equal(stats.tasksDone, 1);
  assert.equal(stats.tasksStarred, 1);
  assert.equal(stats.tasksOverdue, 1);

  // CSV & VTODO ICS round-trip
  const csv = buildAgendaCSV([t1]);
  assert.ok(csv.includes('Tâche'));
  assert.ok(csv.includes('Clients'));
  const ics = buildAgendaICS([t1, t2]);
  assert.ok(ics.includes('BEGIN:VTODO'));
  assert.ok(ics.includes('CATEGORIES:Clients'));
  const parsed = parseICS(ics);
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].kind, 'task');
  assert.equal(parsed[0].task_list, 'Clients');

  // DOM integration for Google Tasks side rail, board, modal kind tabs, subtasks & shortcuts
  const docListeners = new Map();
  const makeEl = (id = '', extra = {}) => {
    const listeners = new Map();
    const classSet = new Set();
    const attrs = new Map();
    return {
      id, value: '', textContent: '', innerHTML: '', hidden: false, disabled: false, checked: false, required: false,
      scrollTop: 0, dataset: { ...(extra.dataset || {}) }, style: {},
      classList: {
        toggle: (c, f) => (f === undefined ? (classSet.has(c) ? classSet.delete(c) : classSet.add(c)) : (f ? classSet.add(c) : classSet.delete(c))),
        add: (c) => classSet.add(c),
        remove: (c) => classSet.delete(c),
        contains: (c) => classSet.has(c),
      },
      setAttribute(k, v) { attrs.set(k, v); },
      getAttribute(k) { return attrs.get(k); },
      focus() {}, click() {}, remove() {}, appendChild() {},
      closest() { return null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      dispatch(t, evt = {}) { return (listeners.get(t) || []).map((fn) => fn({ preventDefault() {}, target: { closest: () => null }, ...evt })); },
    };
  };

  const ids = [
    'gcalShell', 'gcalSidebar', 'gcalPeriodTitle', 'gcalMiniTitle', 'gcalMiniGrid', 'gcalMyCalendars',
    'gcalShowTasksToggle', 'gcalSearchInput', 'gcalViewSelect', 'gcalModeCalendar', 'gcalModeTasks',
    'gcalTasksPanelBtn', 'gcalTasksBadge', 'gcalTasksPanel', 'gcalTasksExpandBtn', 'gcalTasksCloseBtn',
    'gcalTaskListFilter', 'gcalTaskSortSelect', 'gcalTaskQuickForm', 'gcalTaskQuickTitle', 'gcalTaskQuickDate',
    'gcalTaskQuickStar', 'gcalTasksList', 'gcalTasksDoneToggle', 'gcalTasksDoneLabel', 'gcalTasksDoneList',
    'gcalTasksBoard', 'gcalBoardListPills', 'gcalBoardColumns', 'gcalNewListForm', 'gcalNewListInput',
    'gcalQuickTaskModalBtn', 'gcalStage', 'gcalTimeView', 'gcalMonthView', 'gcalScheduleView',
    'gcalPopover', 'gcalPopoverBar', 'gcalPopoverTitle', 'gcalPopoverWhen', 'gcalPopoverMeta',
    'gcalPopoverLocation', 'gcalPopoverDesc', 'gcalPopoverDoneBtn', 'gcalEventModal', 'gcalModalTitle',
    'gcalEventForm', 'gcalFormError', 'gcalTitleInput', 'gcalLocationField', 'gcalTaskFields',
    'gcalTaskListInput', 'gcalTaskListsData', 'gcalStarredInput', 'gcalSubtaskNewInput', 'gcalSubtaskAddBtn',
    'gcalSubtaskEditorList', 'gcalAllDayInput', 'gcalDateInput', 'gcalTimeInput', 'gcalDurationInput',
    'gcalTimeFields', 'gcalLocationInput', 'gcalCategoryInput', 'gcalPriorityInput', 'gcalRecurrenceInput',
    'gcalPinnedInput', 'gcalDoneInput', 'gcalContentInput', 'gcalSaveBtn', 'gcalDeleteBtn', 'gcalDeleteModal',
    'gcalDeleteTargetTitle', 'gcalConfirmDeleteBtn',
  ];
  const elements = new Map(ids.map((id) => [id, makeEl(id)]));
  ['gcalPopover', 'gcalEventModal', 'gcalDeleteModal', 'gcalFormError', 'gcalTasksPanel', 'gcalTasksBoard'].forEach((id) => { elements.get(id).hidden = true; });
  const kindTabs = ['event', 'task'].map((k) => makeEl('', { dataset: { kindTab: k } }));

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  let seq = 10;
  let failFetch = false;

  globalThis.document = {
    body: makeEl('body'),
    createElement: () => makeEl('a'),
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null,
    querySelectorAll: (s) => (s === '[data-kind-tab]' ? kindTabs : []),
    addEventListener(t, fn) { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
  };
  globalThis.window = { innerWidth: 390, showToast() {}, print() {} };
  globalThis.fetch = async (url, opts) => {
    if (failFetch === 'throw') throw new Error('offline');
    if (failFetch === 'err') return { ok: false, status: 400, json: async () => ({ success: false, error: 'Bad' }) };
    const fd = opts?.body;
    const id = url === '/agenda/api/create' ? `tk_${seq++}` : (fd?.get('id') || 'tk1');
    const prev = (id === 'tk1' ? t1 : t2);
    const subtasksRaw = fd?.get('subtasks');
    return {
      ok: true,
      json: async () => ({
        success: true,
        event: {
          ...prev,
          id,
          kind: fd?.get('kind') || prev.kind,
          title: fd?.get('title') || prev.title,
          task_list: fd?.get('task_list') || prev.task_list,
          starred: fd?.has('starred') ? fd.get('starred') === 'true' : prev.starred,
          done: fd?.has('done') ? fd.get('done') === 'true' : prev.done,
          subtasks: subtasksRaw ? JSON.parse(subtasksRaw) : prev.subtasks,
        },
      }),
    };
  };

  try {
    const app = initAgendaApp({ initialEvents: [t1, t2, t4], todayISO: '2026-12-27', csrfToken: 't' });

    // Badge shows 2 open tasks, toggle side panel & quick-add task
    assert.equal(elements.get('gcalTasksBadge').textContent, '2');
    elements.get('gcalTasksPanelBtn').dispatch('click');
    assert.equal(app.state.tasksPanelOpen, true);
    elements.get('gcalTaskQuickStar').dispatch('click');
    elements.get('gcalTaskQuickTitle').value = 'Vérifier facture';
    elements.get('gcalTaskQuickDate').value = '2026-12-28';
    await Promise.all(elements.get('gcalTaskQuickForm').dispatch('submit'));
    assert.ok(app.state.events.some((e) => e.title === 'Vérifier facture' && e.starred));

    // Filter list (all + query matching subtask), sort, toggle done accordion, star, subtask & edit
    app.state.filters.query = 'préparer devis';
    app.renderAll();
    assert.ok(elements.get('gcalTasksList').innerHTML.includes('Rappeler Amine'));
    app.state.filters.query = 'introuvable_xyz';
    app.renderAll();
    assert.ok(elements.get('gcalTasksList').innerHTML.includes('Aucune tâche active'));
    app.state.filters.query = '';
    elements.get('gcalTaskListFilter').value = 'Clients';
    elements.get('gcalTaskListFilter').dispatch('change');
    elements.get('gcalTaskSortSelect').value = 'priority';
    elements.get('gcalTaskSortSelect').dispatch('change');
    elements.get('gcalTasksDoneToggle').dispatch('click');
    assert.equal(elements.get('gcalTasksDoneList').hidden, false);
    await app.toggleStar('tk1');
    await app.toggleSubtask('tk1', 's1');
    assert.equal(app.state.events.find((e) => e.id === 'tk1').subtasks[0].done, true);

    elements.get('gcalTasksPanel').dispatch('click', { target: { closest: (s) => (s === '[data-toggle-star]' ? { dataset: { toggleStar: 'tk1' } } : null) } });
    elements.get('gcalTasksPanel').dispatch('click', { target: { closest: (s) => (s === '[data-edit-task]' ? { dataset: { editTask: 'tk1' } } : null) } });
    assert.equal(elements.get('gcalEventModal').hidden, false);
    assert.equal(elements.get('gcalTaskFields').hidden, false);
    assert.equal(elements.get('gcalLocationField').hidden, true);
    app.closeEditor();

    elements.get('gcalTasksPanel').dispatch('change', { target: { closest: (s) => (s === '[data-subtask-task]' ? { dataset: { subtaskTask: 'tk1', subtaskId: 's1' } } : null) } });
    elements.get('gcalTasksPanel').dispatch('dragstart', {
      target: { closest: (s) => (s === '[data-drag-id]' ? { dataset: { dragId: 'tk1' } } : null) },
      dataTransfer: { setData() {}, effectAllowed: '' },
    });

    // Escape closes mobile Tasks drawer
    app.state.tasksPanelOpen = true;
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.tasksPanelOpen, false);

    // Full-page Google Tasks board: switch mode, create custom list, board add & done toggle
    elements.get('gcalTasksExpandBtn').dispatch('click');
    assert.equal(app.state.mode, 'tasks');
    elements.get('gcalNewListInput').value = 'Entrepôt';
    elements.get('gcalNewListForm').dispatch('submit');
    assert.ok(app.state.customTaskLists.includes('Entrepôt'));
    elements.get('gcalTasksBoard').dispatch('click', { target: { closest: (s) => (s === '[data-board-list]' ? { dataset: { boardList: 'all' } } : null) } });
    elements.get('gcalTasksBoard').dispatch('click', { target: { closest: (s) => (s === '[data-board-done-toggle]' ? { dataset: { boardDoneToggle: 'Mes tâches' } } : null) } });
    const mockInput = { value: 'Nouvelle tâche board' };
    elements.get('gcalTasksBoard').dispatch('submit', {
      target: { closest: (s) => (s === '[data-board-add-form]' ? { dataset: { boardAddForm: 'Entrepôt' }, querySelector: () => mockInput } : null) },
    });
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(mockInput.value, '');

    // Switch back via tasksPanelBtn, toggle showTasks checkbox, open task via Shift+T & subtask editor
    elements.get('gcalTasksPanelBtn').dispatch('click');
    assert.equal(app.state.mode, 'calendar');
    elements.get('gcalTasksCloseBtn').dispatch('click');
    elements.get('gcalShowTasksToggle').checked = false;
    elements.get('gcalShowTasksToggle').dispatch('change');
    assert.equal(app.state.filters.showTasks, false);
    elements.get('gcalModeCalendar').dispatch('click');
    elements.get('gcalModeTasks').dispatch('click');
    elements.get('gcalModeCalendar').dispatch('click');
    elements.get('gcalQuickTaskModalBtn').dispatch('click');
    app.closeEditor();
    (docListeners.get('keydown') || []).forEach((fn) => fn({ key: 'T', shiftKey: true, target: { tagName: 'BODY' }, preventDefault() {} }));
    assert.equal(app.state.editingKind, 'task');
    kindTabs[0].dispatch('click');
    assert.equal(app.state.editingKind, 'event');
    kindTabs[1].dispatch('click');
    elements.get('gcalSubtaskNewInput').value = 'Sub A';
    elements.get('gcalSubtaskAddBtn').dispatch('click');
    elements.get('gcalSubtaskNewInput').value = 'Sub B';
    elements.get('gcalSubtaskNewInput').dispatch('keydown', { key: 'Enter', preventDefault() {} });
    assert.equal(app.state.editingSubtasks.length, 2);
    elements.get('gcalSubtaskEditorList').dispatch('change', { target: { closest: (s) => (s === '[data-edit-sub-toggle]' ? { checked: true, dataset: { editSubToggle: '0' } } : null) } });
    assert.equal(app.state.editingSubtasks[0].done, true);
    elements.get('gcalSubtaskEditorList').dispatch('click', { target: { closest: (s) => (s === '[data-edit-sub-del]' ? { dataset: { editSubDel: '1' } } : null) } });
    assert.equal(app.state.editingSubtasks.length, 1);
    app.closeEditor();

    // Popover for task without date
    app.state.events.push(normalizeEvent({ id: 'tk_nd', kind: 'task', title: 'Sans date', starred: true, task_list: 'Divers' }));
    app.openPopover('tk_nd');
    assert.ok(elements.get('gcalPopoverWhen').textContent.includes('Sans échéance'));
    assert.ok(elements.get('gcalPopoverMeta').textContent.includes('Tâche · Divers'));
    app.closePopover();

    // Error & empty-title paths for createTask / toggleStar / toggleSubtask
    assert.equal(await app.createTask({ title: '   ' }), null);
    for (const mode of ['err', 'throw']) {
      failFetch = mode;
      assert.equal(await app.createTask({ title: 'Fail Task' }), null);
      await app.toggleStar('tk1');
      await app.toggleSubtask('tk1', 's1');
    }
    await app.toggleStar('missing');
    await app.toggleSubtask('missing', 's1');
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
  }
});
