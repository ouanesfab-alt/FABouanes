// FABouanes Google Agenda — Pure calendar/layout engine & DOM controller (ES Module)

export const AGENDA_CATEGORIES = {
  general: { label: 'Général', icon: 'bi-calendar-event', color: '#1a73e8', badge: 'blue' },
  client: { label: 'Client', icon: 'bi-person-check', color: '#0f9d58', badge: 'mint' },
  fournisseur: { label: 'Fournisseur', icon: 'bi-truck', color: '#8e24aa', badge: 'lavender' },
  livraison: { label: 'Livraison', icon: 'bi-box-seam', color: '#f4b400', badge: 'yellow' },
  paiement: { label: 'Paiement', icon: 'bi-cash-coin', color: '#00897b', badge: 'mint' },
  rappel: { label: 'Rappel', icon: 'bi-bell', color: '#ef6c00', badge: 'yellow' },
  urgent: { label: 'Urgent', icon: 'bi-exclamation-octagon', color: '#d93025', badge: 'rose' },
};

export const AGENDA_PRIORITIES = {
  low: { label: 'Basse', rank: 1 },
  normal: { label: 'Normale', rank: 2 },
  high: { label: 'Haute', rank: 3 },
};

export const AGENDA_COLORS = ['blue', 'yellow', 'mint', 'rose', 'lavender', 'black'];

export const AGENDA_COLOR_HEX = {
  blue: '#1a73e8',
  yellow: '#d97706',
  mint: '#0f9d58',
  rose: '#d93025',
  lavender: '#8e24aa',
  black: '#475569',
};

export const AGENDA_RECURRENCES = {
  none: { label: 'Aucune', rrule: '' },
  daily: { label: 'Tous les jours', rrule: 'FREQ=DAILY' },
  weekly: { label: 'Chaque semaine', rrule: 'FREQ=WEEKLY' },
  monthly: { label: 'Chaque mois', rrule: 'FREQ=MONTHLY' },
  yearly: { label: 'Chaque année', rrule: 'FREQ=YEARLY' },
};

const MONTH_NAMES_FR = [
  'janvier', 'février', 'mars', 'avril', 'mai', 'juin',
  'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre',
];

const MONTH_SHORT_FR = [
  'janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin',
  'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.',
];

const WEEKDAY_NAMES_FR = [
  'dimanche', 'lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi',
];

export const WEEKDAY_SHORT_FR = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim'];
export const DEFAULT_TASK_LIST = 'Mes tâches';
export const HOUR_HEIGHT_PX = 48;
export const HOURS = Array.from({ length: 24 }, (_, h) => h);

export function pad2(n) {
  return String(n).padStart(2, '0');
}

export function formatDateISO(year, monthIndex, day) {
  return `${year}-${pad2(monthIndex + 1)}-${pad2(day)}`;
}

export function parseDateISO(iso) {
  if (typeof iso !== 'string') return null;
  const match = iso.trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return null;
  const year = Number(match[1]);
  const monthIndex = Number(match[2]) - 1;
  const day = Number(match[3]);
  const d = new Date(year, monthIndex, day);
  if (d.getFullYear() !== year || d.getMonth() !== monthIndex || d.getDate() !== day) return null;
  return { year, monthIndex, day, date: d };
}

export function getTodayISO(now = new Date()) {
  return formatDateISO(now.getFullYear(), now.getMonth(), now.getDate());
}

export function addDaysISO(iso, deltaDays) {
  const parsed = parseDateISO(iso);
  if (!parsed) return '';
  const d = new Date(parsed.year, parsed.monthIndex, parsed.day + deltaDays);
  return formatDateISO(d.getFullYear(), d.getMonth(), d.getDate());
}

export function addMonths(year, monthIndex, deltaMonths) {
  const d = new Date(year, monthIndex + deltaMonths, 1);
  return { year: d.getFullYear(), monthIndex: d.getMonth() };
}

export function getMonthGridDays(year, monthIndex) {
  const firstOfMonth = new Date(year, monthIndex, 1);
  const startOffset = (firstOfMonth.getDay() + 6) % 7;
  const gridStart = new Date(year, monthIndex, 1 - startOffset);
  return Array.from({ length: 42 }, (_, i) => {
    const d = new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + i);
    return {
      iso: formatDateISO(d.getFullYear(), d.getMonth(), d.getDate()),
      day: d.getDate(),
      monthIndex: d.getMonth(),
      year: d.getFullYear(),
      inCurrentMonth: d.getMonth() === monthIndex && d.getFullYear() === year,
    };
  });
}

export function getWeekDays(anchorISO) {
  const parsed = parseDateISO(anchorISO);
  if (!parsed) return [];
  const offsetFromMonday = (parsed.date.getDay() + 6) % 7;
  const mondayISO = addDaysISO(anchorISO, -offsetFromMonday);
  return Array.from({ length: 7 }, (_, i) => {
    const iso = addDaysISO(mondayISO, i);
    const p = parseDateISO(iso);
    return {
      iso,
      day: p.day,
      monthShort: MONTH_SHORT_FR[p.monthIndex],
      weekdayShort: WEEKDAY_SHORT_FR[i],
      label: formatDateShortFR(iso),
    };
  });
}

export function formatMonthYearFR(year, monthIndex) {
  const m = MONTH_NAMES_FR[monthIndex] || '';
  return `${m.charAt(0).toUpperCase()}${m.slice(1)} ${year}`;
}

export function formatDateLongFR(iso) {
  const parsed = parseDateISO(iso);
  if (!parsed) return '';
  const wd = WEEKDAY_NAMES_FR[parsed.date.getDay()];
  const m = MONTH_NAMES_FR[parsed.monthIndex];
  return `${wd.charAt(0).toUpperCase()}${wd.slice(1)} ${parsed.day} ${m} ${parsed.year}`;
}

export function formatDateShortFR(iso) {
  const parsed = parseDateISO(iso);
  if (!parsed) return '';
  return `${pad2(parsed.day)}/${pad2(parsed.monthIndex + 1)}/${parsed.year}`;
}

export function timeToMinutes(timeStr) {
  const m = String(timeStr || '').trim().match(/^([01]\d|2[0-3]):([0-5]\d)$/);
  if (!m) return null;
  return Number(m[1]) * 60 + Number(m[2]);
}

export function formatEndTime(startTime, durationMin = 60) {
  const start = timeToMinutes(startTime);
  if (start === null) return '';
  const total = Math.min(23 * 60 + 59, start + Math.max(5, Number(durationMin) || 60));
  return `${pad2(Math.floor(total / 60))}:${pad2(total % 60)}`;
}

export function normalizeColor(color) {
  const raw = String(color || '').trim().toLowerCase();
  if (raw === 'gray') return 'black';
  return AGENDA_COLORS.includes(raw) ? raw : 'blue';
}

function normalizeSubtasks(raw) {
  if (!Array.isArray(raw)) return [];
  return raw.slice(0, 50)
    .filter((item) => item && typeof item === 'object' && String(item.title || '').trim())
    .map((item, idx) => ({
      id: String(item.id || `st_${idx}`),
      title: String(item.title).trim().slice(0, 200),
      done: Boolean(item.done),
    }));
}

export function normalizeEvent(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const kind = String(src.kind || 'event').trim().toLowerCase() === 'task' ? 'task' : 'event';
  const taskList = String(src.task_list || DEFAULT_TASK_LIST).trim().slice(0, 60) || DEFAULT_TASK_LIST;
  const category = String(src.category || 'general').toLowerCase();
  const priority = String(src.priority || 'normal').toLowerCase();
  const recurrence = String(src.recurrence || 'none').toLowerCase();
  const validDate = parseDateISO(String(src.date || '')) ? String(src.date).trim() : '';
  const timeMatch = String(src.time || '').trim().match(/^([01]\d|2[0-3]):([0-5]\d)$/);
  const parsedDur = Number(src.duration);
  const duration = Number.isFinite(parsedDur) && parsedDur >= 5 && parsedDur <= 1440 ? Math.round(parsedDur) : 60;
  const time = timeMatch ? timeMatch[0] : '';
  const allDay = src.all_day !== undefined ? Boolean(src.all_day) || !time : !time;
  return {
    id: String(src.id || ''),
    kind,
    task_list: taskList,
    starred: Boolean(src.starred),
    subtasks: normalizeSubtasks(src.subtasks),
    title: String(src.title || 'Sans titre'),
    content: String(src.content || ''),
    location: String(src.location || '').slice(0, 200),
    color: normalizeColor(src.color || 'blue'),
    pinned: Boolean(src.pinned),
    date: validDate,
    time: allDay ? '' : time,
    duration,
    all_day: allDay,
    category: Object.prototype.hasOwnProperty.call(AGENDA_CATEGORIES, category) ? category : 'general',
    priority: Object.prototype.hasOwnProperty.call(AGENDA_PRIORITIES, priority) ? priority : 'normal',
    recurrence: Object.prototype.hasOwnProperty.call(AGENDA_RECURRENCES, recurrence) ? recurrence : 'none',
    done: Boolean(src.done),
    updated_at: Number(src.updated_at || 0),
  };
}

export function getTaskLists(events, extraLists = []) {
  const names = new Set([DEFAULT_TASK_LIST]);
  for (const name of extraLists) {
    const clean = String(name || '').trim().slice(0, 60);
    if (clean) names.add(clean);
  }
  for (const ev of events) {
    if (ev.kind === 'task' && ev.task_list) names.add(ev.task_list);
  }
  return [...names];
}

export function sortTasks(tasks, sortBy = 'date') {
  const copy = [...tasks];
  return copy.sort((a, b) => {
    if (Boolean(a.done) !== Boolean(b.done)) return a.done ? 1 : -1;
    if (sortBy === 'starred' && Boolean(a.starred) !== Boolean(b.starred)) return a.starred ? -1 : 1;
    if (sortBy === 'title') return a.title.localeCompare(b.title, 'fr');
    if (sortBy === 'priority') {
      const pa = (AGENDA_PRIORITIES[a.priority] || AGENDA_PRIORITIES.normal).rank;
      const pb = (AGENDA_PRIORITIES[b.priority] || AGENDA_PRIORITIES.normal).rank;
      if (pa !== pb) return pb - pa;
    }
    const da = a.date || '9999-99-99';
    const db = b.date || '9999-99-99';
    if (da !== db) return da.localeCompare(db);
    return (a.time || '23:59').localeCompare(b.time || '23:59');
  });
}

export function formatTaskDueBadge(task, todayISO = getTodayISO()) {
  if (!task.date) return null;
  const tomorrow = addDaysISO(todayISO, 1);
  const timePart = !task.all_day && task.time ? ` · ${task.time}` : '';
  if (!task.done && task.date < todayISO) {
    return { label: `En retard (${formatDateShortFR(task.date)})${timePart}`, cls: 'is-overdue' };
  }
  if (task.date === todayISO) {
    return { label: `Aujourd'hui${timePart}`, cls: 'is-today' };
  }
  if (task.date === tomorrow) {
    return { label: `Demain${timePart}`, cls: '' };
  }
  return { label: `${formatDateShortFR(task.date)}${timePart}`, cls: '' };
}

function advanceOccurrence(baseParsed, recurrence, stepIndex) {
  if (recurrence === 'daily') {
    const d = new Date(baseParsed.year, baseParsed.monthIndex, baseParsed.day + stepIndex);
    return formatDateISO(d.getFullYear(), d.getMonth(), d.getDate());
  }
  if (recurrence === 'weekly') {
    const d = new Date(baseParsed.year, baseParsed.monthIndex, baseParsed.day + stepIndex * 7);
    return formatDateISO(d.getFullYear(), d.getMonth(), d.getDate());
  }
  if (recurrence === 'monthly') {
    const totalMonths = baseParsed.year * 12 + baseParsed.monthIndex + stepIndex;
    const y = Math.floor(totalMonths / 12);
    const m = totalMonths % 12;
    const maxDay = new Date(y, m + 1, 0).getDate();
    return formatDateISO(y, m, Math.min(baseParsed.day, maxDay));
  }
  if (recurrence === 'yearly') {
    const y = baseParsed.year + stepIndex;
    const maxDay = new Date(y, baseParsed.monthIndex + 1, 0).getDate();
    return formatDateISO(y, baseParsed.monthIndex, Math.min(baseParsed.day, maxDay));
  }
  return '';
}

export function expandRecurringEvents(events, rangeStartISO, rangeEndISO) {
  if (!parseDateISO(rangeStartISO) || !parseDateISO(rangeEndISO)) return [...events];
  const expanded = [];
  for (const ev of events) {
    if (ev.date && ev.date >= rangeStartISO && ev.date <= rangeEndISO) {
      expanded.push(ev);
    }
    if (!ev.date || !ev.recurrence || ev.recurrence === 'none') continue;
    const baseParsed = parseDateISO(ev.date);
    if (!baseParsed || ev.date > rangeEndISO) continue;
    for (let step = 1; step <= 400; step++) {
      const occISO = advanceOccurrence(baseParsed, ev.recurrence, step);
      if (!occISO || occISO > rangeEndISO) break;
      if (occISO >= rangeStartISO) {
        expanded.push({ ...ev, date: occISO, sourceId: ev.id, isVirtual: true });
      }
    }
  }
  return expanded;
}

/**
 * Computes side-by-side column positions for overlapping timed events inside a single day.
 */
export function layoutDayTimedEvents(dayEvents) {
  const timed = dayEvents
    .filter((e) => !e.all_day && timeToMinutes(e.time) !== null)
    .map((e) => {
      const start = timeToMinutes(e.time);
      const end = Math.min(1440, start + Math.max(15, Number(e.duration) || 60));
      return { event: e, start, end, col: 0, totalCols: 1 };
    })
    .sort((a, b) => a.start - b.start || b.end - a.end);

  const clusters = [];
  let activeCluster = [];
  let clusterEnd = -1;

  for (const item of timed) {
    if (activeCluster.length === 0 || item.start < clusterEnd) {
      activeCluster.push(item);
      clusterEnd = Math.max(clusterEnd, item.end);
    } else {
      clusters.push(activeCluster);
      activeCluster = [item];
      clusterEnd = item.end;
    }
  }
  if (activeCluster.length) clusters.push(activeCluster);

  for (const cluster of clusters) {
    const colEnds = [];
    for (const item of cluster) {
      let placed = colEnds.findIndex((endMin) => endMin <= item.start);
      if (placed === -1) {
        placed = colEnds.length;
        colEnds.push(item.end);
      } else {
        colEnds[placed] = item.end;
      }
      item.col = placed;
    }
    const maxCols = Math.max(1, colEnds.length);
    for (const item of cluster) item.totalCols = maxCols;
  }

  return timed;
}

export function sortEvents(events) {
  return [...events].sort((a, b) => {
    const da = a.date || '9999-99-99';
    const db = b.date || '9999-99-99';
    if (da !== db) return da.localeCompare(db);
    if (Boolean(a.all_day) !== Boolean(b.all_day)) return a.all_day ? -1 : 1;
    const ta = a.time || '00:00';
    const tb = b.time || '00:00';
    if (ta !== tb) return ta.localeCompare(tb);
    const pa = (AGENDA_PRIORITIES[a.priority] || AGENDA_PRIORITIES.normal).rank;
    const pb = (AGENDA_PRIORITIES[b.priority] || AGENDA_PRIORITIES.normal).rank;
    if (pa !== pb) return pb - pa;
    return Number(b.updated_at || 0) - Number(a.updated_at || 0);
  });
}

export function filterEvents(events, filters = {}, todayISO = getTodayISO()) {
  const query = String(filters.query || '').trim().toLowerCase();
  const enabledCats = filters.enabledCategories instanceof Set ? filters.enabledCategories : null;
  const showTasks = filters.showTasks !== false;
  const status = String(filters.status || 'all').toLowerCase();

  return events.filter((ev) => {
    if (ev.kind === 'task' && !showTasks) return false;
    if (enabledCats && !enabledCats.has(ev.category)) return false;
    if (status === 'todo' && ev.done) return false;
    if (status === 'done' && !ev.done) return false;
    if (status === 'today' && ev.date !== todayISO) return false;
    if (status === 'overdue' && !(ev.date && ev.date < todayISO && !ev.done)) return false;
    if (status === 'upcoming' && !(ev.date && ev.date > todayISO)) return false;
    if (query) {
      const catLabel = (AGENDA_CATEGORIES[ev.category] || AGENDA_CATEGORIES.general).label.toLowerCase();
      const subText = (ev.subtasks || []).map((s) => s.title).join(' ');
      const hay = `${ev.title} ${ev.content} ${ev.location} ${ev.task_list || ''} ${subText} ${catLabel} ${ev.date}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });
}

export function computeAgendaStats(events, todayISO = getTodayISO()) {
  const stats = {
    total: events.length, today: 0, overdue: 0, upcoming: 0, done: 0, open: 0,
    eventsTotal: 0, tasksOpen: 0, tasksDone: 0, tasksStarred: 0, tasksOverdue: 0,
  };
  for (const ev of events) {
    if (ev.kind === 'task') {
      if (ev.done) stats.tasksDone += 1;
      else {
        stats.tasksOpen += 1;
        if (ev.starred) stats.tasksStarred += 1;
        if (ev.date && ev.date < todayISO) stats.tasksOverdue += 1;
      }
    } else {
      stats.eventsTotal += 1;
    }
    if (ev.done) stats.done += 1;
    else stats.open += 1;
    if (!ev.date) continue;
    if (ev.date === todayISO) stats.today += 1;
    else if (ev.date < todayISO) {
      if (!ev.done) stats.overdue += 1;
    } else stats.upcoming += 1;
  }
  return stats;
}

export function groupEventsByDate(events) {
  const map = new Map();
  for (const ev of events) {
    if (!ev.date) continue;
    if (!map.has(ev.date)) map.set(ev.date, []);
    map.get(ev.date).push(ev);
  }
  for (const [k, list] of map.entries()) {
    map.set(k, sortEvents(list));
  }
  return map;
}

export function escapeHTML(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function csvSafeCell(val) {
  let s = String(val ?? '');
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return `"${s.replace(/"/g, '""')}"`;
}

export function buildAgendaCSV(events) {
  const header = ['Type', 'Liste', 'Date', 'Début', 'Fin', 'Journée entière', 'Titre', 'Lieu', 'Agenda', 'Priorité', 'Récurrence', 'Suivie', 'Statut', 'Description'];
  const rows = sortEvents(events).map((e) => [
    e.kind === 'task' ? 'Tâche' : 'Événement',
    e.kind === 'task' ? (e.task_list || DEFAULT_TASK_LIST) : '',
    e.date || '',
    e.all_day ? '' : (e.time || ''),
    e.all_day ? '' : formatEndTime(e.time, e.duration),
    e.all_day ? 'Oui' : 'Non',
    e.title || '',
    e.location || '',
    (AGENDA_CATEGORIES[e.category] || AGENDA_CATEGORIES.general).label,
    (AGENDA_PRIORITIES[e.priority] || AGENDA_PRIORITIES.normal).label,
    (AGENDA_RECURRENCES[e.recurrence] || AGENDA_RECURRENCES.none).label,
    e.starred ? 'Oui' : 'Non',
    e.done ? 'Terminé' : 'À faire',
    e.content || '',
  ].map(csvSafeCell).join(';'));
  return `\ufeff${[header.map(csvSafeCell).join(';'), ...rows].join('\r\n')}`;
}

function icsEscape(str) {
  return String(str ?? '')
    .replace(/\\/g, '\\\\')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,')
    .replace(/\r?\n/g, '\\n');
}

function icsUnescape(str) {
  return String(str ?? '')
    .replace(/\\n/gi, '\n')
    .replace(/\\,/g, ',')
    .replace(/\\;/g, ';')
    .replace(/\\\\/g, '\\');
}

export function buildAgendaICS(events) {
  const lines = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//FABouanes ERP//Google Agenda//FR',
    'CALSCALE:GREGORIAN',
  ];
  for (const e of events) {
    if (e.kind === 'task') {
      lines.push('BEGIN:VTODO');
      lines.push(`UID:fabouanes-task-${icsEscape(e.id || e.title)}@local`);
      if (parseDateISO(e.date)) {
        const compactDate = e.date.replace(/-/g, '');
        lines.push(!e.all_day && e.time ? `DUE:${compactDate}T${e.time.replace(':', '')}00` : `DUE;VALUE=DATE:${compactDate}`);
      }
      lines.push(`SUMMARY:${icsEscape(e.title)}`);
      if (e.content) lines.push(`DESCRIPTION:${icsEscape(e.content)}`);
      if (e.task_list) lines.push(`CATEGORIES:${icsEscape(e.task_list)}`);
      lines.push(`STATUS:${e.done ? 'COMPLETED' : 'NEEDS-ACTION'}`);
      lines.push('END:VTODO');
      continue;
    }
    if (!parseDateISO(e.date)) continue;
    const compactDate = e.date.replace(/-/g, '');
    lines.push('BEGIN:VEVENT');
    lines.push(`UID:fabouanes-${icsEscape(e.id || compactDate)}@local`);
    if (!e.all_day && e.time) {
      const compactStart = `${e.time.replace(':', '')}00`;
      const endStr = formatEndTime(e.time, e.duration);
      lines.push(`DTSTART:${compactDate}T${compactStart}`);
      if (endStr) lines.push(`DTEND:${compactDate}T${endStr.replace(':', '')}00`);
    } else {
      lines.push(`DTSTART;VALUE=DATE:${compactDate}`);
    }
    lines.push(`SUMMARY:${icsEscape(e.title)}`);
    if (e.location) lines.push(`LOCATION:${icsEscape(e.location)}`);
    if (e.content) lines.push(`DESCRIPTION:${icsEscape(e.content)}`);
    if (e.recurrence && AGENDA_RECURRENCES[e.recurrence]?.rrule) {
      lines.push(`RRULE:${AGENDA_RECURRENCES[e.recurrence].rrule}`);
    }
    lines.push(`STATUS:${e.done ? 'COMPLETED' : 'CONFIRMED'}`);
    lines.push('END:VEVENT');
  }
  lines.push('END:VCALENDAR');
  return lines.join('\r\n');
}

export function parseICS(icsText) {
  const unfolded = String(icsText || '').replace(/\r?\n[ \t]/g, '');
  const events = [];
  let current = null;
  for (const rawLine of unfolded.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (line === 'BEGIN:VEVENT' || line === 'BEGIN:VTODO') {
      const isTask = line === 'BEGIN:VTODO';
      current = {
        kind: isTask ? 'task' : 'event',
        task_list: DEFAULT_TASK_LIST,
        starred: false,
        subtasks: [],
        title: 'Sans titre', content: '', location: '', date: '', time: '',
        duration: 60, all_day: true, category: 'general', priority: 'normal',
        recurrence: 'none', color: 'blue', done: false,
      };
      continue;
    }
    if (line === 'END:VEVENT' || line === 'END:VTODO') {
      if (current && (current.date || current.kind === 'task')) events.push(current);
      current = null;
      continue;
    }
    if (!current) continue;
    const colon = line.indexOf(':');
    if (colon === -1) continue;
    const key = line.slice(0, colon).toUpperCase().split(';')[0];
    const value = line.slice(colon + 1);
    if (key === 'SUMMARY') current.title = icsUnescape(value).trim().slice(0, 200) || 'Sans titre';
    else if (key === 'DESCRIPTION') current.content = icsUnescape(value);
    else if (key === 'LOCATION') current.location = icsUnescape(value).trim().slice(0, 200);
    else if (key === 'CATEGORIES' && current.kind === 'task') current.task_list = icsUnescape(value).trim().slice(0, 60) || DEFAULT_TASK_LIST;
    else if (key === 'DTSTART' || key === 'DUE') {
      const m = value.match(/^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2}))?/);
      if (m) {
        const d = `${m[1]}-${m[2]}-${m[3]}`;
        if (parseDateISO(d)) current.date = d;
        if (m[4] && m[5] && /^([01]\d|2[0-3]):([0-5]\d)$/.test(`${m[4]}:${m[5]}`)) {
          current.time = `${m[4]}:${m[5]}`;
          current.all_day = false;
        }
      }
    } else if (key === 'DTEND') {
      const m = value.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})/);
      if (m && current.time) {
        const startMin = timeToMinutes(current.time);
        const endMin = Number(m[4]) * 60 + Number(m[5]);
        if (startMin !== null && endMin > startMin) current.duration = Math.min(1440, endMin - startMin);
      }
    } else if (key === 'STATUS') {
      current.done = value.trim().toUpperCase() === 'COMPLETED';
    } else if (key === 'RRULE') {
      const f = value.match(/FREQ=(DAILY|WEEKLY|MONTHLY|YEARLY)/i);
      if (f) current.recurrence = f[1].toLowerCase();
    }
  }
  return events;
}

function triggerDownload(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export function initAgendaApp(config = {}) {
  const todayISO = parseDateISO(config.todayISO) ? config.todayISO : getTodayISO();
  const todayParsed = parseDateISO(todayISO);
  const csrfToken = String(config.csrfToken || '');

  const state = {
    events: Array.isArray(config.initialEvents) ? config.initialEvents.map(normalizeEvent) : [],
    mode: 'calendar',
    view: 'week',
    selectedDate: todayISO,
    year: todayParsed.year,
    monthIndex: todayParsed.monthIndex,
    miniYear: todayParsed.year,
    miniMonthIndex: todayParsed.monthIndex,
    sidebarOpen: typeof window === 'undefined' ? true : window.innerWidth >= 992,
    tasksPanelOpen: false,
    tasksDoneExpanded: false,
    selectedTaskList: 'all',
    taskSort: 'date',
    customTaskLists: [],
    boardDoneExpanded: new Set(),
    quickTaskStarred: false,
    editingKind: 'event',
    editingSubtasks: [],
    filters: {
      query: '',
      status: 'all',
      showTasks: true,
      enabledCategories: new Set(Object.keys(AGENDA_CATEGORIES)),
    },
    editingId: null,
    popoverEventId: null,
    deleteTargetId: null,
    isSaving: false,
    hasAutoScrolled: false,
  };

  const $ = (id) => document.getElementById(id);
  const refs = {
    shell: $('gcalShell'),
    sidebar: $('gcalSidebar'),
    periodTitle: $('gcalPeriodTitle'),
    miniTitle: $('gcalMiniTitle'),
    miniGrid: $('gcalMiniGrid'),
    calList: $('gcalMyCalendars'),
    showTasksToggle: $('gcalShowTasksToggle'),
    searchInput: $('gcalSearchInput'),
    viewSelect: $('gcalViewSelect'),
    modeCalendarBtn: $('gcalModeCalendar'),
    modeTasksBtn: $('gcalModeTasks'),
    tasksPanelBtn: $('gcalTasksPanelBtn'),
    tasksBadge: $('gcalTasksBadge'),
    tasksPanel: $('gcalTasksPanel'),
    taskListFilter: $('gcalTaskListFilter'),
    taskSortSelect: $('gcalTaskSortSelect'),
    taskQuickForm: $('gcalTaskQuickForm'),
    taskQuickTitle: $('gcalTaskQuickTitle'),
    taskQuickDate: $('gcalTaskQuickDate'),
    taskQuickStar: $('gcalTaskQuickStar'),
    tasksList: $('gcalTasksList'),
    tasksDoneToggle: $('gcalTasksDoneToggle'),
    tasksDoneLabel: $('gcalTasksDoneLabel'),
    tasksDoneList: $('gcalTasksDoneList'),
    tasksBoard: $('gcalTasksBoard'),
    boardListPills: $('gcalBoardListPills'),
    boardColumns: $('gcalBoardColumns'),
    newListForm: $('gcalNewListForm'),
    newListInput: $('gcalNewListInput'),
    stage: $('gcalStage'),
    timeView: $('gcalTimeView'),
    monthView: $('gcalMonthView'),
    scheduleView: $('gcalScheduleView'),
    popover: $('gcalPopover'),
    popoverBar: $('gcalPopoverBar'),
    popoverTitle: $('gcalPopoverTitle'),
    popoverWhen: $('gcalPopoverWhen'),
    popoverMeta: $('gcalPopoverMeta'),
    popoverLocation: $('gcalPopoverLocation'),
    popoverDesc: $('gcalPopoverDesc'),
    popoverDoneBtn: $('gcalPopoverDoneBtn'),
    modal: $('gcalEventModal'),
    modalTitle: $('gcalModalTitle'),
    form: $('gcalEventForm'),
    errorBox: $('gcalFormError'),
    titleInput: $('gcalTitleInput'),
    locationField: $('gcalLocationField'),
    taskFields: $('gcalTaskFields'),
    taskListInput: $('gcalTaskListInput'),
    taskListsData: $('gcalTaskListsData'),
    starredInput: $('gcalStarredInput'),
    subtaskNewInput: $('gcalSubtaskNewInput'),
    subtaskAddBtn: $('gcalSubtaskAddBtn'),
    subtaskEditorList: $('gcalSubtaskEditorList'),
    allDayInput: $('gcalAllDayInput'),
    dateInput: $('gcalDateInput'),
    timeInput: $('gcalTimeInput'),
    durationInput: $('gcalDurationInput'),
    timeRow: $('gcalTimeFields'),
    locationInput: $('gcalLocationInput'),
    catInput: $('gcalCategoryInput'),
    prioInput: $('gcalPriorityInput'),
    recurrenceInput: $('gcalRecurrenceInput'),
    pinInput: $('gcalPinnedInput'),
    doneInput: $('gcalDoneInput'),
    contentInput: $('gcalContentInput'),
    saveBtn: $('gcalSaveBtn'),
    deleteBtn: $('gcalDeleteBtn'),
    deleteModal: $('gcalDeleteModal'),
    deleteLabel: $('gcalDeleteTargetTitle'),
    confirmDeleteBtn: $('gcalConfirmDeleteBtn'),
    printArea: $('gcalPrintArea'),
    printTitle: $('gcalPrintTitle'),
    printBody: $('gcalPrintBody'),
  };

  const notify = (msg, type = 'info') => {
    if (typeof window !== 'undefined' && typeof window.showToast === 'function') {
      window.showToast(msg, type);
    }
  };

  function getFiltered() {
    return sortEvents(filterEvents(state.events, state.filters, todayISO));
  }

  function updateSidebarAndStats() {
    const stats = computeAgendaStats(state.events, todayISO);
    const set = (id, val) => { const el = $(id); if (el) el.textContent = String(val); };
    set('gcalStatToday', stats.today);
    set('gcalStatOverdue', stats.overdue);
    set('gcalStatUpcoming', stats.upcoming);
    set('gcalStatDone', stats.done);
    if (refs.shell) {
      refs.shell.classList.toggle('sidebar-collapsed', !state.sidebarOpen);
      refs.shell.classList.toggle('tasks-open', state.tasksPanelOpen && state.mode === 'calendar');
      refs.shell.classList.toggle('mode-tasks', state.mode === 'tasks');
    }
    if (refs.tasksPanel) refs.tasksPanel.hidden = !(state.tasksPanelOpen && state.mode === 'calendar');
    if (refs.tasksBoard) refs.tasksBoard.hidden = state.mode !== 'tasks';
    if (refs.viewSelect) refs.viewSelect.hidden = state.mode === 'tasks';
    if (refs.tasksPanelBtn) {
      refs.tasksPanelBtn.classList.toggle('active', state.tasksPanelOpen);
      refs.tasksPanelBtn.setAttribute('aria-expanded', state.tasksPanelOpen ? 'true' : 'false');
    }
    if (refs.tasksBadge) {
      refs.tasksBadge.textContent = String(stats.tasksOpen);
      refs.tasksBadge.hidden = stats.tasksOpen === 0;
    }
    if (refs.modeCalendarBtn) {
      const calActive = state.mode === 'calendar';
      refs.modeCalendarBtn.classList.toggle('active', calActive);
      refs.modeCalendarBtn.setAttribute('aria-pressed', calActive ? 'true' : 'false');
    }
    if (refs.modeTasksBtn) {
      const tasksActive = state.mode === 'tasks';
      refs.modeTasksBtn.classList.toggle('active', tasksActive);
      refs.modeTasksBtn.setAttribute('aria-pressed', tasksActive ? 'true' : 'false');
    }
    document.querySelectorAll('[data-status-filter]').forEach((btn) => {
      const active = state.filters.status === btn.dataset.statusFilter;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function renderMiniCalendar() {
    if (!refs.miniGrid) return;
    if (refs.miniTitle) refs.miniTitle.textContent = formatMonthYearFR(state.miniYear, state.miniMonthIndex);
    const cells = getMonthGridDays(state.miniYear, state.miniMonthIndex);
    const expanded = expandRecurringEvents(getFiltered(), cells[0].iso, cells[cells.length - 1].iso);
    const byDate = groupEventsByDate(expanded);
    const head = ['L', 'M', 'M', 'J', 'V', 'S', 'D'].map((d) => `<span class="gcal-mini-wd">${d}</span>`).join('');
    const days = cells.map((c) => {
      const hasEv = (byDate.get(c.iso) || []).length > 0;
      const cls = [
        'gcal-mini-day',
        c.inCurrentMonth ? '' : 'is-outside',
        c.iso === todayISO ? 'is-today' : '',
        c.iso === state.selectedDate ? 'is-selected' : '',
        hasEv ? 'has-event' : '',
      ].filter(Boolean).join(' ');
      return `<button type="button" class="${cls}" data-mini-date="${c.iso}" aria-label="${escapeHTML(formatDateLongFR(c.iso))}">${c.day}</button>`;
    }).join('');
    refs.miniGrid.innerHTML = head + days;
  }

  function renderTimeGrid(days, filtered) {
    if (!refs.timeView) return;
    const expanded = expandRecurringEvents(filtered, days[0].iso, days[days.length - 1].iso);
    const byDate = groupEventsByDate(expanded);
    const now = new Date();
    const nowMinutes = now.getHours() * 60 + now.getMinutes();
    const colsCount = days.length;

    const headCols = days.map((d) => {
      const isToday = d.iso === todayISO;
      return `
        <button type="button" class="gcal-time-day-head ${isToday ? 'is-today' : ''}" data-jump-day="${d.iso}">
          <span class="gcal-time-wd">${d.weekdayShort.toUpperCase()}</span>
          <span class="gcal-time-num">${d.day}</span>
        </button>
      `;
    }).join('');

    const allDayCols = days.map((d) => {
      const allDays = (byDate.get(d.iso) || []).filter((e) => e.all_day || timeToMinutes(e.time) === null);
      const chips = allDays.map((e) => {
        const eid = escapeHTML(e.sourceId || e.id);
        const taskCls = e.kind === 'task' ? 'is-task' : '';
        const taskIcon = e.kind === 'task' ? `<span class="gcal-ev-task-icon">${e.done ? '✓' : '○'}</span>` : '';
        return `<button type="button" class="gcal-allday-chip color-${escapeHTML(e.color)} ${taskCls} ${e.done ? 'is-done' : ''}" draggable="true" data-drag-id="${eid}" data-event-id="${eid}" title="${escapeHTML(e.title)}">${taskIcon}${e.recurrence !== 'none' ? '↻ ' : ''}${escapeHTML(e.title)}</button>`;
      }).join('');
      return `<div class="gcal-allday-cell" data-drop-date="${d.iso}" data-drop-allday="1">${chips}</div>`;
    }).join('');

    const axisRows = HOURS.map((h) => `<div class="gcal-hour-label">${h === 0 ? '' : `${pad2(h)}:00`}</div>`).join('');

    const dayCols = days.map((d) => {
      const dayItems = byDate.get(d.iso) || [];
      const positioned = layoutDayTimedEvents(dayItems);
      const slots = HOURS.map((h) => `<div class="gcal-hour-slot" data-slot-date="${d.iso}" data-slot-hour="${pad2(h)}" data-drop-date="${d.iso}" data-drop-time="${pad2(h)}:00"></div>`).join('');
      const eventBlocks = positioned.map(({ event, start, end, col, totalCols }) => {
        const top = (start / 60) * HOUR_HEIGHT_PX;
        const height = Math.max(24, ((end - start) / 60) * HOUR_HEIGHT_PX - 2);
        const widthPct = 100 / totalCols;
        const leftPct = col * widthPct;
        const eid = escapeHTML(event.sourceId || event.id);
        const endStr = formatEndTime(event.time, event.duration);
        const tooltip = [event.title, `${event.time}${endStr ? ` – ${endStr}` : ''}`, event.location].filter(Boolean).join(' · ');
        const taskCls = event.kind === 'task' ? 'is-task' : '';
        const taskIcon = event.kind === 'task' ? `<span class="gcal-ev-task-icon">${event.done ? '✓' : '○'}</span>` : '';
        return `
          <button type="button"
            class="gcal-time-event color-${escapeHTML(event.color)} ${taskCls} ${event.done ? 'is-done' : ''}"
            draggable="true"
            data-drag-id="${eid}"
            data-event-id="${eid}"
            title="${escapeHTML(tooltip)}"
            style="top:${top}px;height:${height}px;left:calc(${leftPct}% + 2px);width:calc(${widthPct}% - 4px);">
            <span class="gcal-ev-title">${taskIcon}${event.recurrence !== 'none' ? '↻ ' : ''}${escapeHTML(event.title)}</span>
            <span class="gcal-ev-time">${escapeHTML(event.time)}${endStr ? ` – ${escapeHTML(endStr)}` : ''}</span>
            ${event.location && height >= 48 ? `<span class="gcal-ev-loc"><i class="bi bi-geo-alt"></i> ${escapeHTML(event.location)}</span>` : ''}
          </button>
        `;
      }).join('');
      const nowLine = d.iso === todayISO
        ? `<div class="gcal-now-line" style="top:${(nowMinutes / 60) * HOUR_HEIGHT_PX}px;"><span class="gcal-now-dot"></span></div>`
        : '';
      return `<div class="gcal-day-col ${d.iso === todayISO ? 'is-today' : ''}">${slots}${eventBlocks}${nowLine}</div>`;
    }).join('');

    refs.timeView.innerHTML = `
      <div class="gcal-time-header" style="--gcal-cols:${colsCount};">
        <div class="gcal-gutter-head">GMT+1</div>
        ${headCols}
      </div>
      <div class="gcal-allday-row" style="--gcal-cols:${colsCount};">
        <div class="gcal-allday-label">Journée</div>
        ${allDayCols}
      </div>
      <div class="gcal-time-scroll" id="gcalTimeScroll">
        <div class="gcal-time-body" style="--gcal-cols:${colsCount};height:${24 * HOUR_HEIGHT_PX}px;">
          <div class="gcal-time-axis">${axisRows}</div>
          ${dayCols}
        </div>
      </div>
    `;

    const scroller = $('gcalTimeScroll');
    if (scroller && !state.hasAutoScrolled) {
      scroller.scrollTop = 7.5 * HOUR_HEIGHT_PX;
      state.hasAutoScrolled = true;
    }
  }

  function renderMonthView(filtered) {
    if (!refs.monthView) return;
    if (refs.periodTitle) refs.periodTitle.textContent = formatMonthYearFR(state.year, state.monthIndex);
    const cells = getMonthGridDays(state.year, state.monthIndex);
    const expanded = expandRecurringEvents(filtered, cells[0].iso, cells[cells.length - 1].iso);
    const byDate = groupEventsByDate(expanded);

    const head = WEEKDAY_SHORT_FR.map((d) => `<div class="gcal-month-wd">${d}</div>`).join('');
    const body = cells.map((cell) => {
      const items = byDate.get(cell.iso) || [];
      const isToday = cell.iso === todayISO;
      const cls = ['gcal-month-cell', cell.inCurrentMonth ? '' : 'is-outside', isToday ? 'is-today' : ''].filter(Boolean).join(' ');
      const pills = items.slice(0, 3).map((e) => {
        const eid = escapeHTML(e.sourceId || e.id);
        const dotColor = AGENDA_COLOR_HEX[e.color] || AGENDA_COLOR_HEX.blue;
        const prefix = !e.all_day && e.time ? `<span class="gcal-mpill-time">${escapeHTML(e.time)}</span> ` : '';
        const pillTip = [e.title, e.all_day ? 'Toute la journée' : e.time, e.location].filter(Boolean).join(' · ');
        const taskIcon = e.kind === 'task' ? `<span class="gcal-ev-task-icon">${e.done ? '✓' : '○'}</span>` : '';
        return `<button type="button" class="gcal-month-pill ${e.all_day ? `is-solid color-${escapeHTML(e.color)}` : ''} ${e.done ? 'is-done' : ''}" draggable="true" data-drag-id="${eid}" data-event-id="${eid}" title="${escapeHTML(pillTip)}"><span class="gcal-mpill-dot" style="background:${dotColor};"></span>${prefix}<span class="gcal-mpill-text">${taskIcon}${e.recurrence !== 'none' ? '↻ ' : ''}${escapeHTML(e.title)}</span></button>`;
      }).join('');
      const more = items.length > 3 ? `<button type="button" class="gcal-month-more" data-jump-day="${cell.iso}">+${items.length - 3} de plus</button>` : '';
      return `
        <div class="${cls}" data-slot-date="${cell.iso}" data-drop-date="${cell.iso}" data-drop-allday="1">
          <div class="gcal-month-num-row">
            <button type="button" class="gcal-month-num" data-jump-day="${cell.iso}" ${isToday ? 'aria-current="date"' : ''}>${cell.day}</button>
          </div>
          <div class="gcal-month-pills">${pills}${more}</div>
        </div>
      `;
    }).join('');
    refs.monthView.innerHTML = `<div class="gcal-month-grid">${head}${body}</div>`;
  }

  function renderScheduleView(filtered) {
    if (!refs.scheduleView) return;
    if (refs.periodTitle) refs.periodTitle.textContent = 'Planning';
    const rangeStart = addDaysISO(todayISO, -30);
    const rangeEnd = addDaysISO(todayISO, 90);
    const expanded = sortEvents(expandRecurringEvents(filtered, rangeStart, rangeEnd));
    if (!expanded.length) {
      refs.scheduleView.innerHTML = '<div class="gcal-empty"><i class="bi bi-calendar3"></i><p>Aucun événement planifié sur cette période.</p></div>';
      return;
    }
    const grouped = groupEventsByDate(expanded);
    const sortedDates = [...grouped.keys()].sort();
    refs.scheduleView.innerHTML = sortedDates.map((iso) => {
      const p = parseDateISO(iso);
      const wdShort = WEEKDAY_SHORT_FR[(p.date.getDay() + 6) % 7].toUpperCase();
      const rows = grouped.get(iso).map((e) => {
        const eid = escapeHTML(e.sourceId || e.id);
        const dotColor = AGENDA_COLOR_HEX[e.color] || AGENDA_COLOR_HEX.blue;
        const when = e.all_day || !e.time ? 'Toute la journée' : `${e.time} – ${formatEndTime(e.time, e.duration)}`;
        const catLabel = (AGENDA_CATEGORIES[e.category] || AGENDA_CATEGORIES.general).label;
        return `
          <div class="gcal-sched-row ${e.done ? 'is-done' : ''}">
            <span class="gcal-sched-dot" style="background:${dotColor};"></span>
            <span class="gcal-sched-time">${escapeHTML(when)}</span>
            <button type="button" class="gcal-sched-main" data-event-id="${eid}">
              <span class="gcal-sched-title">${e.kind === 'task' ? `${e.done ? '✓ ' : '○ '}` : ''}${e.recurrence !== 'none' ? '↻ ' : ''}${escapeHTML(e.title)}</span>
              <span class="gcal-sched-sub">${e.kind === 'task' ? escapeHTML(e.task_list || DEFAULT_TASK_LIST) : escapeHTML(catLabel)}${e.location ? ` · ${escapeHTML(e.location)}` : ''}</span>
            </button>
            <button type="button" class="gcal-sched-check ${e.done ? 'checked' : ''}" data-toggle-done="${eid}" aria-label="${e.done ? 'Marquer à faire' : 'Marquer terminé'}">
              <i class="bi ${e.done ? 'bi-check-circle-fill' : 'bi-circle'}"></i>
            </button>
          </div>
        `;
      }).join('');
      return `
        <div class="gcal-sched-day ${iso === todayISO ? 'is-today' : ''}">
          <div class="gcal-sched-date">
            <span class="gcal-sched-dnum">${p.day}</span>
            <span class="gcal-sched-dmeta">${MONTH_SHORT_FR[p.monthIndex]} · ${wdShort}</span>
          </div>
          <div class="gcal-sched-list">${rows}</div>
        </div>
      `;
    }).join('');
  }

  function getFilteredTasks(listFilter = state.selectedTaskList) {
    const q = String(state.filters.query || '').trim().toLowerCase();
    const list = state.events.filter((ev) => {
      if (ev.kind !== 'task') return false;
      if (listFilter === '__starred__' && !ev.starred) return false;
      if (listFilter !== 'all' && listFilter !== '__starred__' && ev.task_list !== listFilter) return false;
      if (q) {
        const subText = (ev.subtasks || []).map((s) => s.title).join(' ');
        const hay = `${ev.title} ${ev.content} ${ev.task_list} ${subText}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    return sortTasks(list, state.taskSort);
  }

  function renderTaskRowHTML(t, showListChip = true) {
    const tid = escapeHTML(t.id);
    const due = formatTaskDueBadge(t, todayISO);
    const subs = t.subtasks || [];
    const subDone = subs.filter((s) => s.done).length;
    const chips = [
      due ? `<span class="gcal-task-chip ${due.cls}">${escapeHTML(due.label)}</span>` : '',
      showListChip && t.task_list ? `<span class="gcal-task-chip">${escapeHTML(t.task_list)}</span>` : '',
      subs.length ? `<span class="gcal-task-chip">${subDone}/${subs.length} sous-tâches</span>` : '',
    ].filter(Boolean).join('');
    const subRows = subs.length
      ? `<div class="gcal-subtask-list">${subs.map((s) => `<label class="gcal-subtask-row ${s.done ? 'is-done' : ''}"><input type="checkbox" data-subtask-task="${tid}" data-subtask-id="${escapeHTML(s.id)}" ${s.done ? 'checked' : ''}><span>${escapeHTML(s.title)}</span></label>`).join('')}</div>`
      : '';
    return `
      <div class="gcal-task-item ${t.done ? 'is-done' : ''}" draggable="true" data-drag-id="${tid}">
        <div class="gcal-task-main-row">
          <button type="button" class="gcal-task-check ${t.done ? 'checked' : ''}" data-toggle-done="${tid}" aria-label="${t.done ? 'Marquer à faire' : 'Marquer terminée'}"><i class="bi bi-check2"></i></button>
          <button type="button" class="gcal-task-body" data-edit-task="${tid}">
            <span class="gcal-task-text">${escapeHTML(t.title)}</span>
            ${chips ? `<span class="gcal-task-chips">${chips}</span>` : ''}
          </button>
          <button type="button" class="gcal-task-star ${t.starred ? 'is-starred' : ''}" data-toggle-star="${tid}" aria-pressed="${t.starred ? 'true' : 'false'}" aria-label="${t.starred ? 'Retirer des suivies' : 'Marquer comme suivie'}">
            <i class="bi ${t.starred ? 'bi-star-fill' : 'bi-star'}"></i>
          </button>
        </div>
        ${subRows}
      </div>
    `;
  }

  function renderTasksPanel() {
    const lists = getTaskLists(state.events, state.customTaskLists);
    if (refs.taskListsData) {
      refs.taskListsData.innerHTML = lists.map((l) => `<option value="${escapeHTML(l)}"></option>`).join('');
    }
    if (refs.taskListFilter) {
      const currentVal = state.selectedTaskList;
      refs.taskListFilter.innerHTML = [
        '<option value="all">Toutes les tâches</option>',
        '<option value="__starred__">★ Suivies</option>',
        ...lists.map((l) => `<option value="${escapeHTML(l)}">${escapeHTML(l)}</option>`),
      ].join('');
      refs.taskListFilter.value = ['all', '__starred__', ...lists].includes(currentVal) ? currentVal : 'all';
    }
    if (!refs.tasksList) return;
    const tasks = getFilteredTasks(state.selectedTaskList);
    const active = tasks.filter((t) => !t.done);
    const done = tasks.filter((t) => t.done);
    const showListChip = state.selectedTaskList === 'all' || state.selectedTaskList === '__starred__';
    refs.tasksList.innerHTML = active.length
      ? active.map((t) => renderTaskRowHTML(t, showListChip)).join('')
      : '<div class="gcal-tasks-empty"><i class="bi bi-check2-circle fs-3 d-block mb-1 opacity-50"></i>Aucune tâche active.</div>';
    if (refs.tasksDoneLabel) refs.tasksDoneLabel.textContent = `Terminées (${done.length})`;
    if (refs.tasksDoneToggle) refs.tasksDoneToggle.setAttribute('aria-expanded', state.tasksDoneExpanded ? 'true' : 'false');
    if (refs.tasksDoneList) {
      refs.tasksDoneList.hidden = !state.tasksDoneExpanded;
      refs.tasksDoneList.innerHTML = done.map((t) => renderTaskRowHTML(t, showListChip)).join('');
    }
  }

  function renderTasksBoard() {
    if (!refs.tasksBoard || !refs.boardColumns) return;
    const lists = getTaskLists(state.events, state.customTaskLists);
    if (refs.boardListPills) {
      const pills = [
        { id: 'all', label: 'Toutes' },
        { id: '__starred__', label: '★ Suivies' },
        ...lists.map((l) => ({ id: l, label: l })),
      ];
      refs.boardListPills.innerHTML = pills.map((p) => {
        const active = state.selectedTaskList === p.id;
        return `<button type="button" class="gcal-board-pill ${active ? 'active' : ''}" data-board-list="${escapeHTML(p.id)}" aria-pressed="${active ? 'true' : 'false'}">${escapeHTML(p.label)}</button>`;
      }).join('');
    }

    const visibleLists = state.selectedTaskList === 'all' || state.selectedTaskList === '__starred__'
      ? lists
      : lists.filter((l) => l === state.selectedTaskList);
    if (refs.periodTitle && state.mode === 'tasks') refs.periodTitle.textContent = 'Google Tasks';

    refs.boardColumns.innerHTML = visibleLists.map((listName) => {
      const listId = escapeHTML(listName);
      const tasks = getFilteredTasks(state.selectedTaskList === '__starred__' ? '__starred__' : listName)
        .filter((t) => t.task_list === listName);
      const active = tasks.filter((t) => !t.done);
      const done = tasks.filter((t) => t.done);
      const expanded = state.boardDoneExpanded.has(listName);
      return `
        <section class="gcal-board-card" data-board-card="${listId}">
          <div class="gcal-board-card-head">
            <h3 class="gcal-board-card-title">${listId}</h3>
            <span class="gcal-stat-count">${active.length}</span>
          </div>
          <form class="gcal-board-add-form" data-board-add-form="${listId}" novalidate>
            <input type="text" class="form-control form-control-sm" data-board-add-input maxlength="200" placeholder="Ajouter une tâche..." aria-label="Ajouter une tâche dans ${listId}">
            <button type="submit" class="btn btn-sm btn-primary text-nowrap" aria-label="Ajouter"><i class="bi bi-plus-lg"></i></button>
          </form>
          <div>${active.length ? active.map((t) => renderTaskRowHTML(t, false)).join('') : '<div class="gcal-tasks-empty">Aucune tâche active.</div>'}</div>
          ${done.length ? `
            <button type="button" class="gcal-tasks-done-toggle" data-board-done-toggle="${listId}" aria-expanded="${expanded ? 'true' : 'false'}">
              <span>Terminées (${done.length})</span>
              <i class="bi ${expanded ? 'bi-chevron-up' : 'bi-chevron-down'}"></i>
            </button>
            <div ${expanded ? '' : 'hidden'}>${done.map((t) => renderTaskRowHTML(t, false)).join('')}</div>
          ` : ''}
        </section>
      `;
    }).join('');
  }

  function renderAll() {
    updateSidebarAndStats();
    renderMiniCalendar();
    renderTasksPanel();
    if (state.mode === 'tasks') {
      renderTasksBoard();
      return;
    }
    const filtered = getFiltered();

    if (refs.viewSelect) refs.viewSelect.value = state.view;
    document.querySelectorAll('[data-view-btn]').forEach((b) => {
      const active = b.dataset.viewBtn === state.view;
      b.classList.toggle('active', active);
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
    });

    if (refs.timeView) refs.timeView.hidden = !(state.view === 'day' || state.view === 'week');
    if (refs.monthView) refs.monthView.hidden = state.view !== 'month';
    if (refs.scheduleView) refs.scheduleView.hidden = state.view !== 'schedule';

    if (state.view === 'day') {
      const p = parseDateISO(state.selectedDate);
      const day = {
        iso: state.selectedDate,
        day: p.day,
        monthShort: MONTH_SHORT_FR[p.monthIndex],
        weekdayShort: WEEKDAY_SHORT_FR[(p.date.getDay() + 6) % 7],
        label: formatDateShortFR(state.selectedDate),
      };
      if (refs.periodTitle) refs.periodTitle.textContent = formatDateLongFR(state.selectedDate);
      renderTimeGrid([day], filtered);
    } else if (state.view === 'week') {
      const days = getWeekDays(state.selectedDate);
      if (refs.periodTitle && days.length === 7) {
        const sameMonth = days[0].monthShort === days[6].monthShort;
        refs.periodTitle.textContent = sameMonth
          ? `${formatMonthYearFR(parseDateISO(days[0].iso).year, parseDateISO(days[0].iso).monthIndex)}`
          : `${days[0].monthShort} – ${days[6].monthShort} ${parseDateISO(days[6].iso).year}`;
      }
      renderTimeGrid(days, filtered);
    } else if (state.view === 'month') {
      renderMonthView(filtered);
    } else {
      renderScheduleView(filtered);
    }
  }

  function closePopover() {
    state.popoverEventId = null;
    if (refs.popover) refs.popover.hidden = true;
  }

  function openPopover(eventId) {
    const ev = state.events.find((e) => e.id === eventId);
    if (!ev || !refs.popover) return;
    state.popoverEventId = eventId;
    const hex = AGENDA_COLOR_HEX[ev.color] || AGENDA_COLOR_HEX.blue;
    if (refs.popoverBar) refs.popoverBar.style.background = hex;
    if (refs.popoverTitle) refs.popoverTitle.textContent = ev.title;
    if (refs.popoverWhen) {
      const dateStr = ev.date ? formatDateLongFR(ev.date) : 'Sans échéance';
      const timeStr = !ev.date ? '' : (ev.all_day || !ev.time ? ' · Toute la journée' : ` · ${ev.time} – ${formatEndTime(ev.time, ev.duration)}`);
      const recStr = ev.recurrence !== 'none' ? ` · ↻ ${AGENDA_RECURRENCES[ev.recurrence]?.label}` : '';
      refs.popoverWhen.textContent = `${dateStr}${timeStr}${recStr}`;
    }
    if (refs.popoverMeta) {
      const cat = (AGENDA_CATEGORIES[ev.category] || AGENDA_CATEGORIES.general).label;
      const prio = (AGENDA_PRIORITIES[ev.priority] || AGENDA_PRIORITIES.normal).label;
      const kindLabel = ev.kind === 'task' ? `Tâche · ${ev.task_list || DEFAULT_TASK_LIST}${ev.starred ? ' · ★' : ''}` : cat;
      refs.popoverMeta.textContent = `${kindLabel} · Priorité ${prio.toLowerCase()}${ev.done ? ' · Terminé' : ''}`;
    }
    if (refs.popoverLocation) {
      refs.popoverLocation.textContent = ev.location || '';
      refs.popoverLocation.hidden = !ev.location;
    }
    if (refs.popoverDesc) {
      refs.popoverDesc.textContent = ev.content || '';
      refs.popoverDesc.hidden = !ev.content;
    }
    if (refs.popoverDoneBtn) {
      refs.popoverDoneBtn.innerHTML = ev.done ? '<i class="bi bi-arrow-counterclockwise me-1"></i>Réouvrir' : '<i class="bi bi-check2 me-1"></i>Terminer';
    }
    refs.popover.hidden = false;
  }

  function setSelectedColor(color) {
    const safe = normalizeColor(color);
    document.querySelectorAll('.gcal-color-dot').forEach((d) => {
      const active = d.dataset.color === safe;
      d.classList.toggle('active', active);
      d.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function syncAllDayToggle() {
    const isAllDay = Boolean(refs.allDayInput?.checked);
    if (refs.timeRow) refs.timeRow.classList.toggle('is-allday', isAllDay);
    if (refs.timeInput) refs.timeInput.disabled = isAllDay;
    if (refs.durationInput) refs.durationInput.disabled = isAllDay;
  }

  function showError(msg) {
    if (!refs.errorBox) return;
    refs.errorBox.textContent = msg || '';
    refs.errorBox.hidden = !msg;
    if (msg) refs.errorBox.focus?.();
  }

  function syncKindUI() {
    const isTask = state.editingKind === 'task';
    document.querySelectorAll('[data-kind-tab]').forEach((tab) => {
      const active = tab.dataset.kindTab === state.editingKind;
      tab.classList.toggle('active', active);
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    if (refs.locationField) refs.locationField.hidden = isTask;
    if (refs.taskFields) refs.taskFields.hidden = !isTask;
    if (refs.dateInput) refs.dateInput.required = !isTask;
    if (refs.modalTitle) {
      if (state.editingId) refs.modalTitle.textContent = isTask ? 'Modifier la tâche' : 'Modifier l’événement';
      else refs.modalTitle.textContent = isTask ? 'Nouvelle tâche' : 'Nouvel événement';
    }
  }

  function renderSubtaskEditor() {
    if (!refs.subtaskEditorList) return;
    refs.subtaskEditorList.innerHTML = state.editingSubtasks.map((s, idx) => `
      <div class="gcal-subtask-edit-row">
        <input type="checkbox" class="form-check-input m-0" data-edit-sub-toggle="${idx}" ${s.done ? 'checked' : ''} aria-label="Sous-tâche terminée">
        <span class="${s.done ? 'text-decoration-line-through text-muted' : ''}">${escapeHTML(s.title)}</span>
        <button type="button" class="btn btn-sm btn-outline-secondary py-0 px-2" data-edit-sub-del="${idx}" aria-label="Supprimer la sous-tâche"><i class="bi bi-x"></i></button>
      </div>
    `).join('');
  }

  function openEditor(ev = null, preset = {}) {
    closePopover();
    if (typeof window !== 'undefined' && window.innerWidth < 992 && state.sidebarOpen) {
      state.sidebarOpen = false;
      updateSidebarAndStats();
    }
    showError('');
    if (ev) {
      state.editingId = ev.id;
      state.editingKind = ev.kind === 'task' ? 'task' : 'event';
      state.editingSubtasks = (ev.subtasks || []).map((s) => ({ ...s }));
      if (refs.titleInput) refs.titleInput.value = ev.title;
      if (refs.dateInput) refs.dateInput.value = ev.date || (state.editingKind === 'task' ? '' : state.selectedDate);
      if (refs.allDayInput) refs.allDayInput.checked = Boolean(ev.all_day);
      if (refs.timeInput) refs.timeInput.value = ev.time || '09:00';
      if (refs.durationInput) refs.durationInput.value = String(ev.duration || 60);
      if (refs.locationInput) refs.locationInput.value = ev.location || '';
      if (refs.taskListInput) refs.taskListInput.value = ev.task_list || DEFAULT_TASK_LIST;
      if (refs.starredInput) refs.starredInput.checked = Boolean(ev.starred);
      if (refs.catInput) refs.catInput.value = ev.category || 'general';
      if (refs.prioInput) refs.prioInput.value = ev.priority || 'normal';
      if (refs.recurrenceInput) refs.recurrenceInput.value = ev.recurrence || 'none';
      if (refs.pinInput) refs.pinInput.checked = Boolean(ev.pinned);
      if (refs.doneInput) refs.doneInput.checked = Boolean(ev.done);
      if (refs.contentInput) refs.contentInput.value = ev.content || '';
      setSelectedColor(ev.color || 'blue');
      if (refs.deleteBtn) refs.deleteBtn.hidden = false;
    } else {
      state.editingId = null;
      state.editingKind = preset.kind === 'task' ? 'task' : 'event';
      state.editingSubtasks = [];
      if (refs.titleInput) refs.titleInput.value = '';
      if (refs.dateInput) refs.dateInput.value = preset.date !== undefined ? preset.date : (state.editingKind === 'task' ? '' : state.selectedDate);
      const hasTime = Boolean(preset.time);
      if (refs.allDayInput) refs.allDayInput.checked = preset.allDay !== undefined ? preset.allDay : (state.editingKind === 'task' ? true : (!hasTime && preset.defaultTimed === false));
      if (refs.timeInput) refs.timeInput.value = preset.time || '09:00';
      if (refs.durationInput) refs.durationInput.value = String(preset.duration || 60);
      if (refs.locationInput) refs.locationInput.value = '';
      if (refs.taskListInput) refs.taskListInput.value = preset.taskList || (state.selectedTaskList !== 'all' && state.selectedTaskList !== '__starred__' ? state.selectedTaskList : DEFAULT_TASK_LIST);
      if (refs.starredInput) refs.starredInput.checked = Boolean(preset.starred);
      if (refs.catInput) refs.catInput.value = 'general';
      if (refs.prioInput) refs.prioInput.value = 'normal';
      if (refs.recurrenceInput) refs.recurrenceInput.value = 'none';
      if (refs.pinInput) refs.pinInput.checked = false;
      if (refs.doneInput) refs.doneInput.checked = false;
      if (refs.contentInput) refs.contentInput.value = '';
      setSelectedColor('blue');
      if (refs.deleteBtn) refs.deleteBtn.hidden = true;
    }
    syncKindUI();
    renderSubtaskEditor();
    syncAllDayToggle();
    if (refs.modal) {
      refs.modal.hidden = false;
      document.body.classList.add('gcal-modal-open');
      setTimeout(() => refs.titleInput?.focus(), 20);
    }
  }

  function closeEditor() {
    if (refs.modal) refs.modal.hidden = true;
    document.body.classList.remove('gcal-modal-open');
    showError('');
  }

  function openDeleteConfirm(eventId) {
    const ev = state.events.find((e) => e.id === eventId);
    if (!ev) return;
    closePopover();
    state.deleteTargetId = eventId;
    if (refs.deleteLabel) refs.deleteLabel.textContent = ev.title;
    if (refs.deleteModal) {
      refs.deleteModal.hidden = false;
      document.body.classList.add('gcal-modal-open');
      setTimeout(() => refs.confirmDeleteBtn?.focus(), 20);
    }
  }

  function closeDeleteConfirm() {
    state.deleteTargetId = null;
    if (refs.deleteModal) refs.deleteModal.hidden = true;
    if (!refs.modal || refs.modal.hidden) document.body.classList.remove('gcal-modal-open');
  }

  async function saveEditor() {
    if (state.isSaving) return;
    const title = (refs.titleInput?.value || '').trim();
    if (!title) { showError('Veuillez saisir un titre.'); return; }
    const isTask = state.editingKind === 'task';
    const dateVal = (refs.dateInput?.value || '').trim();
    if ((!isTask || dateVal) && !parseDateISO(dateVal)) { showError('Veuillez choisir une date valide.'); return; }
    const isAllDay = Boolean(refs.allDayInput?.checked);
    const timeVal = isAllDay ? '' : (refs.timeInput?.value || '').trim();
    if (!isAllDay && timeVal && timeToMinutes(timeVal) === null) { showError('Heure invalide (HH:MM).'); return; }

    showError('');
    state.isSaving = true;
    if (refs.saveBtn) refs.saveBtn.disabled = true;

    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    if (state.editingId) fd.append('id', state.editingId);
    fd.append('kind', state.editingKind);
    fd.append('task_list', (refs.taskListInput?.value || '').trim() || DEFAULT_TASK_LIST);
    fd.append('starred', refs.starredInput?.checked ? 'true' : 'false');
    fd.append('subtasks', JSON.stringify(state.editingSubtasks));
    fd.append('title', title);
    fd.append('content', refs.contentInput?.value || '');
    fd.append('location', (refs.locationInput?.value || '').trim());
    fd.append('color', document.querySelector('.gcal-color-dot.active')?.dataset.color || 'blue');
    fd.append('date', dateVal);
    fd.append('all_day', isAllDay ? 'true' : 'false');
    fd.append('time', timeVal);
    fd.append('duration', String(refs.durationInput?.value || 60));
    fd.append('category', refs.catInput?.value || 'general');
    fd.append('priority', refs.prioInput?.value || 'normal');
    fd.append('recurrence', refs.recurrenceInput?.value || 'none');
    fd.append('pinned', refs.pinInput?.checked ? 'true' : 'false');
    fd.append('done', refs.doneInput?.checked ? 'true' : 'false');

    const url = state.editingId ? '/agenda/api/save' : '/agenda/api/create';
    try {
      const resp = await fetch(url, { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) {
        showError(data.error || `Erreur serveur (HTTP ${resp.status}).`);
        return;
      }
      const saved = normalizeEvent(savedRaw);
      const idx = state.events.findIndex((e) => e.id === saved.id);
      if (idx >= 0) state.events[idx] = saved;
      else state.events.unshift(saved);
      if (saved.date) {
        state.selectedDate = saved.date;
        const p = parseDateISO(saved.date);
        if (p) { state.year = p.year; state.monthIndex = p.monthIndex; state.miniYear = p.year; state.miniMonthIndex = p.monthIndex; }
      }
      renderAll();
      closeEditor();
      const label = state.editingKind === 'task' ? 'Tâche' : 'Événement';
      notify(state.editingId ? `${label} mis(e) à jour.` : `${label} créé(e).`, 'success');
    } catch (_) {
      showError('Impossible de contacter le serveur.');
    } finally {
      state.isSaving = false;
      if (refs.saveBtn) refs.saveBtn.disabled = false;
    }
  }

  async function toggleDone(eventId) {
    const ev = state.events.find((e) => e.id === eventId);
    if (!ev) return;
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('id', ev.id);
    fd.append('done', ev.done ? 'false' : 'true');
    try {
      const resp = await fetch('/agenda/api/save', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) { notify(data.error || 'Mise à jour impossible.', 'danger'); return; }
      const idx = state.events.findIndex((e) => e.id === eventId);
      if (idx >= 0) state.events[idx] = normalizeEvent(savedRaw);
      closePopover();
      renderAll();
    } catch (_) {
      notify('Erreur réseau.', 'danger');
    }
  }

  async function duplicateEvent(eventId) {
    const ev = state.events.find((e) => e.id === eventId);
    if (!ev) return;
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('kind', ev.kind || 'event');
    fd.append('task_list', ev.task_list || DEFAULT_TASK_LIST);
    fd.append('starred', ev.starred ? 'true' : 'false');
    fd.append('subtasks', JSON.stringify(ev.subtasks || []));
    fd.append('title', `${ev.title} (copie)`);
    fd.append('content', ev.content);
    fd.append('location', ev.location);
    fd.append('color', ev.color);
    fd.append('date', ev.date);
    fd.append('all_day', ev.all_day ? 'true' : 'false');
    fd.append('time', ev.time);
    fd.append('duration', String(ev.duration));
    fd.append('category', ev.category);
    fd.append('priority', ev.priority);
    fd.append('recurrence', ev.recurrence);
    try {
      const resp = await fetch('/agenda/api/create', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (resp.ok && data.success && savedRaw) {
        state.events.unshift(normalizeEvent(savedRaw));
        closePopover();
        renderAll();
        notify('Événement dupliqué.', 'success');
      }
    } catch (_) { notify('Duplication impossible.', 'danger'); }
  }

  async function createTask({ title, date = '', taskList = DEFAULT_TASK_LIST, starred = false } = {}) {
    const cleanTitle = String(title || '').trim();
    if (!cleanTitle) { notify('Veuillez saisir un titre de tâche.', 'warning'); return null; }
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('kind', 'task');
    fd.append('title', cleanTitle);
    fd.append('task_list', String(taskList || DEFAULT_TASK_LIST).trim() || DEFAULT_TASK_LIST);
    fd.append('starred', starred ? 'true' : 'false');
    fd.append('date', parseDateISO(date) ? date : '');
    fd.append('all_day', 'true');
    fd.append('color', 'blue');
    try {
      const resp = await fetch('/agenda/api/create', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) { notify(data.error || 'Création impossible.', 'danger'); return null; }
      const saved = normalizeEvent(savedRaw);
      state.events.unshift(saved);
      renderAll();
      notify('Tâche ajoutée.', 'success');
      return saved;
    } catch (_) {
      notify('Erreur réseau.', 'danger');
      return null;
    }
  }

  async function toggleStar(taskId) {
    const ev = state.events.find((e) => e.id === taskId);
    if (!ev) return;
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('id', ev.id);
    fd.append('starred', ev.starred ? 'false' : 'true');
    try {
      const resp = await fetch('/agenda/api/save', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) { notify(data.error || 'Mise à jour impossible.', 'danger'); return; }
      const idx = state.events.findIndex((e) => e.id === taskId);
      if (idx >= 0) state.events[idx] = normalizeEvent(savedRaw);
      renderAll();
    } catch (_) { notify('Erreur réseau.', 'danger'); }
  }

  async function toggleSubtask(taskId, subtaskId) {
    const ev = state.events.find((e) => e.id === taskId);
    if (!ev) return;
    const nextSubs = (ev.subtasks || []).map((s) => (s.id === subtaskId ? { ...s, done: !s.done } : s));
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('id', ev.id);
    fd.append('subtasks', JSON.stringify(nextSubs));
    try {
      const resp = await fetch('/agenda/api/save', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) { notify(data.error || 'Mise à jour impossible.', 'danger'); return; }
      const idx = state.events.findIndex((e) => e.id === taskId);
      if (idx >= 0) state.events[idx] = normalizeEvent(savedRaw);
      renderAll();
    } catch (_) { notify('Erreur réseau.', 'danger'); }
  }

  function setMode(mode) {
    if (!['calendar', 'tasks'].includes(mode)) return;
    state.mode = mode;
    if (mode === 'tasks' && typeof window !== 'undefined' && window.innerWidth < 992) {
      state.sidebarOpen = false;
      state.tasksPanelOpen = false;
    }
    renderAll();
  }

  function toggleTasksPanel(force) {
    state.tasksPanelOpen = typeof force === 'boolean' ? force : !state.tasksPanelOpen;
    if (state.tasksPanelOpen && typeof window !== 'undefined' && window.innerWidth < 992) {
      state.sidebarOpen = false;
    }
    updateSidebarAndStats();
    if (state.tasksPanelOpen) renderTasksPanel();
  }

  async function moveEvent(eventId, targetDate, targetTime = null, makeAllDay = false) {
    if (!eventId || !parseDateISO(targetDate)) return false;
    const ev = state.events.find((e) => e.id === eventId);
    if (!ev) return false;
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('id', ev.id);
    fd.append('date', targetDate);
    if (makeAllDay) {
      fd.append('all_day', 'true');
      fd.append('time', '');
    } else if (targetTime) {
      fd.append('all_day', 'false');
      fd.append('time', targetTime);
    }
    try {
      const resp = await fetch('/agenda/api/save', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      const savedRaw = data.event || data.note;
      if (!resp.ok || !data.success || !savedRaw) return false;
      const idx = state.events.findIndex((e) => e.id === eventId);
      if (idx >= 0) state.events[idx] = normalizeEvent(savedRaw);
      renderAll();
      notify(`Déplacé au ${formatDateShortFR(targetDate)}${targetTime ? ` à ${targetTime}` : ''}.`, 'success');
      return true;
    } catch (_) { return false; }
  }

  async function confirmDelete() {
    const id = state.deleteTargetId;
    if (!id) return;
    const fd = new FormData();
    fd.append('csrf_token', csrfToken);
    fd.append('id', id);
    try {
      const resp = await fetch('/agenda/api/delete', { method: 'POST', body: fd });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.success) { notify(data.error || 'Suppression impossible.', 'danger'); return; }
      state.events = state.events.filter((e) => e.id !== id);
      closeDeleteConfirm();
      closeEditor();
      renderAll();
      notify('Événement supprimé.', 'success');
    } catch (_) { notify('Erreur réseau.', 'danger'); }
  }

  async function importICSFile(file) {
    if (!file) return 0;
    const parsed = parseICS(await file.text());
    if (!parsed.length) { notify('Aucun événement valide dans ce fichier .ics.', 'warning'); return 0; }
    let count = 0;
    for (const ev of parsed.slice(0, 100)) {
      const fd = new FormData();
      fd.append('csrf_token', csrfToken);
      Object.entries({
        title: ev.title, content: ev.content, location: ev.location, date: ev.date,
        time: ev.time, duration: String(ev.duration), all_day: ev.all_day ? 'true' : 'false',
        category: ev.category, priority: ev.priority, recurrence: ev.recurrence,
        color: ev.color, done: ev.done ? 'true' : 'false',
      }).forEach(([k, v]) => fd.append(k, v));
      try {
        const resp = await fetch('/agenda/api/create', { method: 'POST', body: fd });
        const data = await resp.json().catch(() => ({}));
        const savedRaw = data.event || data.note;
        if (resp.ok && data.success && savedRaw) { state.events.unshift(normalizeEvent(savedRaw)); count += 1; }
      } catch (_) { /* continue */ }
    }
    renderAll();
    notify(`${count} événement(s) importé(s).`, count > 0 ? 'success' : 'warning');
    return count;
  }

  function printPlanning() {
    if (!refs.printArea || !refs.printBody) return;
    if (refs.printTitle) refs.printTitle.textContent = `Agenda FABouanes — ${formatMonthYearFR(state.year, state.monthIndex)}`;
    const items = getFiltered();
    refs.printBody.innerHTML = items.length
      ? items.map((e) => {
          const when = `${formatDateShortFR(e.date)} ${e.all_day || !e.time ? '(Journée)' : `${e.time}–${formatEndTime(e.time, e.duration)}`}`;
          return `<div class="gcal-print-row"><strong>[${e.done ? 'x' : ' '}] ${escapeHTML(e.title)}</strong><span>${escapeHTML(when)} · ${escapeHTML((AGENDA_CATEGORIES[e.category] || AGENDA_CATEGORIES.general).label)}</span>${e.location ? `<div>${escapeHTML(e.location)}</div>` : ''}${e.content ? `<div>${escapeHTML(e.content)}</div>` : ''}</div>`;
        }).join('')
      : '<p>Aucun événement à imprimer.</p>';
    refs.printArea.classList.remove('d-none');
    if (typeof window !== 'undefined' && typeof window.print === 'function') window.print();
    setTimeout(() => refs.printArea?.classList.add('d-none'), 300);
  }

  function navigatePeriod(delta) {
    if (state.view === 'day') {
      state.selectedDate = addDaysISO(state.selectedDate, delta);
    } else if (state.view === 'week') {
      state.selectedDate = addDaysISO(state.selectedDate, delta * 7);
    } else {
      const next = addMonths(state.year, state.monthIndex, delta);
      state.year = next.year;
      state.monthIndex = next.monthIndex;
      state.selectedDate = formatDateISO(next.year, next.monthIndex, 1);
    }
    const p = parseDateISO(state.selectedDate);
    if (p) { state.year = p.year; state.monthIndex = p.monthIndex; state.miniYear = p.year; state.miniMonthIndex = p.monthIndex; }
    renderAll();
  }

  function setView(viewName) {
    if (!['day', 'week', 'month', 'schedule'].includes(viewName)) return;
    state.view = viewName;
    if (viewName === 'day' || viewName === 'week') state.hasAutoScrolled = false;
    renderAll();
  }

  function goToday() {
    state.selectedDate = todayISO;
    state.year = todayParsed.year;
    state.monthIndex = todayParsed.monthIndex;
    state.miniYear = todayParsed.year;
    state.miniMonthIndex = todayParsed.monthIndex;
    state.hasAutoScrolled = false;
    renderAll();
  }

  // Event bindings
  $('gcalMenuToggle')?.addEventListener('click', () => { state.sidebarOpen = !state.sidebarOpen; updateSidebarAndStats(); });
  $('gcalCreateBtn')?.addEventListener('click', () => openEditor(null, { date: state.selectedDate, time: '09:00' }));
  $('gcalTodayBtn')?.addEventListener('click', goToday);
  $('gcalPrevBtn')?.addEventListener('click', () => navigatePeriod(-1));
  $('gcalNextBtn')?.addEventListener('click', () => navigatePeriod(1));
  refs.viewSelect?.addEventListener('change', () => setView(refs.viewSelect.value));
  document.querySelectorAll('[data-view-btn]').forEach((b) => b.addEventListener('click', () => setView(b.dataset.viewBtn)));

  $('gcalMiniPrev')?.addEventListener('click', () => {
    const n = addMonths(state.miniYear, state.miniMonthIndex, -1);
    state.miniYear = n.year; state.miniMonthIndex = n.monthIndex; renderMiniCalendar();
  });
  $('gcalMiniNext')?.addEventListener('click', () => {
    const n = addMonths(state.miniYear, state.miniMonthIndex, 1);
    state.miniYear = n.year; state.miniMonthIndex = n.monthIndex; renderMiniCalendar();
  });
  refs.miniGrid?.addEventListener('click', (e) => {
    const btn = e.target.closest?.('[data-mini-date]');
    if (!btn) return;
    state.selectedDate = btn.dataset.miniDate;
    const p = parseDateISO(state.selectedDate);
    if (p) { state.year = p.year; state.monthIndex = p.monthIndex; state.miniYear = p.year; state.miniMonthIndex = p.monthIndex; }
    if (state.view === 'schedule') state.view = 'day';
    renderAll();
  });

  refs.calList?.addEventListener('change', (e) => {
    const cb = e.target.closest?.('[data-cal-cat]');
    if (!cb) return;
    if (cb.checked) state.filters.enabledCategories.add(cb.dataset.calCat);
    else state.filters.enabledCategories.delete(cb.dataset.calCat);
    renderAll();
  });
  document.querySelectorAll('[data-status-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const val = btn.dataset.statusFilter;
      state.filters.status = state.filters.status === val ? 'all' : val;
      if (state.filters.status !== 'all') state.view = 'schedule';
      renderAll();
    });
  });
  refs.searchInput?.addEventListener('input', () => { state.filters.query = refs.searchInput.value; renderAll(); });

  // Delegated calendar stage clicks & drag-drop
  const handleStageClick = (e) => {
    const toggleBtn = e.target.closest?.('[data-toggle-done]');
    if (toggleBtn) { toggleDone(toggleBtn.dataset.toggleDone); return; }
    const evBtn = e.target.closest?.('[data-event-id]');
    if (evBtn) { openPopover(evBtn.dataset.eventId); return; }
    const jumpBtn = e.target.closest?.('[data-jump-day]');
    if (jumpBtn) {
      state.selectedDate = jumpBtn.dataset.jumpDay;
      const p = parseDateISO(state.selectedDate);
      if (p) { state.year = p.year; state.monthIndex = p.monthIndex; }
      setView('day');
      return;
    }
    const slot = e.target.closest?.('[data-slot-date]');
    if (slot) {
      const date = slot.dataset.slotDate;
      const time = slot.dataset.slotHour ? `${slot.dataset.slotHour}:00` : '';
      openEditor(null, { date, time, allDay: !time });
    }
  };
  refs.stage?.addEventListener('click', handleStageClick);

  // Mode & Google Tasks panel/board bindings
  refs.modeCalendarBtn?.addEventListener('click', () => setMode('calendar'));
  refs.modeTasksBtn?.addEventListener('click', () => setMode('tasks'));
  refs.tasksPanelBtn?.addEventListener('click', () => {
    if (state.mode === 'tasks') setMode('calendar');
    toggleTasksPanel();
  });
  $('gcalTasksCloseBtn')?.addEventListener('click', () => toggleTasksPanel(false));
  $('gcalTasksExpandBtn')?.addEventListener('click', () => setMode('tasks'));
  $('gcalQuickTaskModalBtn')?.addEventListener('click', () => openEditor(null, { kind: 'task', date: state.selectedDate }));
  refs.showTasksToggle?.addEventListener('change', () => {
    state.filters.showTasks = Boolean(refs.showTasksToggle.checked);
    renderAll();
  });
  refs.taskListFilter?.addEventListener('change', () => {
    state.selectedTaskList = refs.taskListFilter.value || 'all';
    renderTasksPanel();
  });
  refs.taskSortSelect?.addEventListener('change', () => {
    state.taskSort = refs.taskSortSelect.value || 'date';
    renderTasksPanel();
    if (state.mode === 'tasks') renderTasksBoard();
  });
  refs.taskQuickStar?.addEventListener('click', () => {
    state.quickTaskStarred = !state.quickTaskStarred;
    refs.taskQuickStar.classList.toggle('is-starred', state.quickTaskStarred);
    refs.taskQuickStar.setAttribute('aria-pressed', state.quickTaskStarred ? 'true' : 'false');
    refs.taskQuickStar.innerHTML = `<i class="bi ${state.quickTaskStarred ? 'bi-star-fill' : 'bi-star'}"></i>`;
  });
  refs.taskQuickForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const listTarget = state.selectedTaskList !== 'all' && state.selectedTaskList !== '__starred__'
      ? state.selectedTaskList
      : DEFAULT_TASK_LIST;
    const created = await createTask({
      title: refs.taskQuickTitle?.value || '',
      date: refs.taskQuickDate?.value || '',
      taskList: listTarget,
      starred: state.quickTaskStarred,
    });
    if (created) {
      if (refs.taskQuickTitle) refs.taskQuickTitle.value = '';
      if (refs.taskQuickDate) refs.taskQuickDate.value = '';
      state.quickTaskStarred = false;
      if (refs.taskQuickStar) {
        refs.taskQuickStar.classList.remove('is-starred');
        refs.taskQuickStar.setAttribute('aria-pressed', 'false');
        refs.taskQuickStar.innerHTML = '<i class="bi bi-star"></i>';
      }
    }
  });
  refs.tasksDoneToggle?.addEventListener('click', () => {
    state.tasksDoneExpanded = !state.tasksDoneExpanded;
    renderTasksPanel();
  });

  const handleTaskContainerClick = (e) => {
    const toggleBtn = e.target.closest?.('[data-toggle-done]');
    if (toggleBtn) { toggleDone(toggleBtn.dataset.toggleDone); return; }
    const starBtn = e.target.closest?.('[data-toggle-star]');
    if (starBtn) { toggleStar(starBtn.dataset.toggleStar); return; }
    const editBtn = e.target.closest?.('[data-edit-task]');
    if (editBtn) {
      const ev = state.events.find((x) => x.id === editBtn.dataset.editTask);
      if (ev) openEditor(ev);
      return;
    }
    const boardListBtn = e.target.closest?.('[data-board-list]');
    if (boardListBtn) {
      state.selectedTaskList = boardListBtn.dataset.boardList;
      renderTasksPanel();
      renderTasksBoard();
      return;
    }
    const boardDoneBtn = e.target.closest?.('[data-board-done-toggle]');
    if (boardDoneBtn) {
      const name = boardDoneBtn.dataset.boardDoneToggle;
      if (state.boardDoneExpanded.has(name)) state.boardDoneExpanded.delete(name);
      else state.boardDoneExpanded.add(name);
      renderTasksBoard();
    }
  };
  const handleTaskSubtaskChange = (e) => {
    const cb = e.target.closest?.('[data-subtask-task]');
    if (cb) toggleSubtask(cb.dataset.subtaskTask, cb.dataset.subtaskId);
  };
  const handleDragStart = (e) => {
    const item = e.target.closest?.('[data-drag-id]');
    if (!item || !e.dataTransfer) return;
    e.dataTransfer.setData('text/plain', item.dataset.dragId);
    e.dataTransfer.effectAllowed = 'move';
  };

  refs.tasksPanel?.addEventListener('click', handleTaskContainerClick);
  refs.tasksPanel?.addEventListener('change', handleTaskSubtaskChange);
  refs.tasksPanel?.addEventListener('dragstart', handleDragStart);
  refs.tasksBoard?.addEventListener('click', handleTaskContainerClick);
  refs.tasksBoard?.addEventListener('change', handleTaskSubtaskChange);
  refs.tasksBoard?.addEventListener('submit', async (e) => {
    const addForm = e.target.closest?.('[data-board-add-form]');
    if (!addForm) return;
    e.preventDefault();
    const input = addForm.querySelector?.('[data-board-add-input]');
    const created = await createTask({
      title: input?.value || '',
      taskList: addForm.dataset.boardAddForm,
      starred: state.selectedTaskList === '__starred__',
    });
    if (created && input) input.value = '';
  });
  refs.newListForm?.addEventListener('submit', (e) => {
    e.preventDefault();
    const name = String(refs.newListInput?.value || '').trim().slice(0, 60);
    if (!name) return;
    if (!state.customTaskLists.includes(name)) state.customTaskLists.push(name);
    state.selectedTaskList = name;
    if (refs.newListInput) refs.newListInput.value = '';
    renderTasksPanel();
    renderTasksBoard();
    notify(`Liste « ${name} » créée.`, 'success');
  });

  // Event / Task kind switcher & subtask editor in modal
  document.querySelectorAll('[data-kind-tab]').forEach((tab) => {
    tab.addEventListener('click', () => {
      state.editingKind = tab.dataset.kindTab === 'task' ? 'task' : 'event';
      syncKindUI();
    });
  });
  const addSubtaskFromInput = () => {
    const title = String(refs.subtaskNewInput?.value || '').trim().slice(0, 200);
    if (!title) return;
    state.editingSubtasks.push({ id: `st_${Date.now()}_${state.editingSubtasks.length}`, title, done: false });
    if (refs.subtaskNewInput) refs.subtaskNewInput.value = '';
    renderSubtaskEditor();
  };
  refs.subtaskAddBtn?.addEventListener('click', addSubtaskFromInput);
  refs.subtaskNewInput?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); addSubtaskFromInput(); }
  });
  refs.subtaskEditorList?.addEventListener('change', (e) => {
    const cb = e.target.closest?.('[data-edit-sub-toggle]');
    if (!cb) return;
    const idx = Number(cb.dataset.editSubToggle);
    if (state.editingSubtasks[idx]) state.editingSubtasks[idx].done = Boolean(cb.checked);
    renderSubtaskEditor();
  });
  refs.subtaskEditorList?.addEventListener('click', (e) => {
    const btn = e.target.closest?.('[data-edit-sub-del]');
    if (!btn) return;
    const idx = Number(btn.dataset.editSubDel);
    state.editingSubtasks.splice(idx, 1);
    renderSubtaskEditor();
  });

  refs.stage?.addEventListener('dragstart', handleDragStart);
  refs.stage?.addEventListener('dragover', (e) => {
    const target = e.target.closest?.('[data-drop-date]');
    if (!target) return;
    e.preventDefault();
    target.classList.add('is-drag-over');
  });
  refs.stage?.addEventListener('dragleave', (e) => {
    e.target.closest?.('[data-drop-date]')?.classList.remove('is-drag-over');
  });
  refs.stage?.addEventListener('drop', (e) => {
    const target = e.target.closest?.('[data-drop-date]');
    if (!target) return;
    e.preventDefault();
    target.classList.remove('is-drag-over');
    const dragId = e.dataTransfer?.getData('text/plain') || '';
    if (dragId) moveEvent(dragId, target.dataset.dropDate, target.dataset.dropTime || null, Boolean(target.dataset.dropAllDay || target.dataset.dropAllday));
  });

  // Popover actions
  $('gcalPopoverClose')?.addEventListener('click', closePopover);
  $('gcalPopoverEditBtn')?.addEventListener('click', () => {
    const ev = state.events.find((e) => e.id === state.popoverEventId);
    if (ev) openEditor(ev);
  });
  $('gcalPopoverDoneBtn')?.addEventListener('click', () => { if (state.popoverEventId) toggleDone(state.popoverEventId); });
  $('gcalPopoverDupBtn')?.addEventListener('click', () => { if (state.popoverEventId) duplicateEvent(state.popoverEventId); });
  $('gcalPopoverDelBtn')?.addEventListener('click', () => { if (state.popoverEventId) openDeleteConfirm(state.popoverEventId); });

  // Editor & delete modals
  refs.allDayInput?.addEventListener('change', syncAllDayToggle);
  refs.form?.addEventListener('submit', (e) => { e.preventDefault(); saveEditor(); });
  document.querySelectorAll('[data-close-editor]').forEach((el) => el.addEventListener('click', closeEditor));
  document.querySelectorAll('[data-close-delete]').forEach((el) => el.addEventListener('click', closeDeleteConfirm));
  document.querySelectorAll('.gcal-color-dot').forEach((dot) => dot.addEventListener('click', () => setSelectedColor(dot.dataset.color)));
  refs.deleteBtn?.addEventListener('click', () => { if (state.editingId) openDeleteConfirm(state.editingId); });
  refs.confirmDeleteBtn?.addEventListener('click', confirmDelete);

  // Import / Export / Print
  $('gcalExportIcsBtn')?.addEventListener('click', () => triggerDownload(`agenda_${todayISO}.ics`, buildAgendaICS(getFiltered()), 'text/calendar;charset=utf-8'));
  $('gcalExportCsvBtn')?.addEventListener('click', () => triggerDownload(`agenda_${todayISO}.csv`, buildAgendaCSV(getFiltered()), 'text/csv;charset=utf-8'));
  const importInput = $('gcalImportIcsInput');
  $('gcalImportIcsBtn')?.addEventListener('click', () => importInput?.click());
  importInput?.addEventListener('change', async () => { if (importInput.files?.[0]) await importICSFile(importInput.files[0]); importInput.value = ''; });
  $('gcalPrintBtn')?.addEventListener('click', printPlanning);

  // Google Calendar keyboard shortcuts
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (refs.deleteModal && !refs.deleteModal.hidden) { closeDeleteConfirm(); return; }
      if (refs.modal && !refs.modal.hidden) { closeEditor(); return; }
      if (refs.popover && !refs.popover.hidden) { closePopover(); return; }
      if (typeof window !== 'undefined' && window.innerWidth < 992 && state.tasksPanelOpen) {
        state.tasksPanelOpen = false;
        updateSidebarAndStats();
        return;
      }
      if (typeof window !== 'undefined' && window.innerWidth < 992 && state.sidebarOpen) {
        state.sidebarOpen = false;
        updateSidebarAndStats();
        return;
      }
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && refs.modal && !refs.modal.hidden) {
      e.preventDefault(); saveEditor(); return;
    }
    const tag = (e.target?.tagName || '').toLowerCase();
    const inputType = String(e.target?.type || '').toLowerCase();
    const isTextField = ['textarea', 'select'].includes(tag)
      || (tag === 'input' && !['checkbox', 'radio', 'button', 'submit', 'reset'].includes(inputType))
      || Boolean(e.target?.isContentEditable);
    if (isTextField || e.ctrlKey || e.metaKey || e.altKey) return;
    if ((refs.modal && !refs.modal.hidden) || (refs.deleteModal && !refs.deleteModal.hidden)) return;
    const k = e.key.toLowerCase();
    if (k === 'c') { e.preventDefault(); openEditor(null, { date: state.selectedDate, time: '09:00' }); }
    else if (k === 't' && e.shiftKey) { e.preventDefault(); openEditor(null, { kind: 'task', date: state.selectedDate }); }
    else if (k === 't') goToday();
    else if (k === 'd') setView('day');
    else if (k === 'w') setView('week');
    else if (k === 'm') setView('month');
    else if (k === 'a') setView('schedule');
    else if (k === 'j') navigatePeriod(1);
    else if (k === 'k') navigatePeriod(-1);
  });

  renderAll();
  return {
    state, renderAll, setView, setMode, toggleTasksPanel, goToday,
    openEditor, closeEditor, saveEditor, toggleDone, duplicateEvent,
    createTask, toggleStar, toggleSubtask, moveEvent, importICSFile,
    openPopover, closePopover,
  };
}
