'use strict';

// Strava activities: the list in Fitness > Body & Gym, and intake beside activity in the Nutrition day view.
window.Activities = (() => {
  const tr = (k, v) => I18N.t(k, v);
  const num = (n, d = 0) => I18N.fmtNum(n, d);
  const box = $('#activities'), body = $('#activities-body');
  let rows = [], today = null, failed = false, windowDays = 7;

  const addDays = (day, n) => toD(toT(day) + n * DAY);
  const sum = (list, key) => list.reduce((total, row) => total + (row[key] || 0), 0);
  const between = (start, end) => rows.filter(row => row.date >= start && row.date <= end);
  const typeName = type => {
    const key = 'act.type.' + type, name = tr(key);
    return name === key ? type : name;
  };
  const clock = seconds => {
    const s = Math.round(seconds), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
    const pad = n => String(n).padStart(2, '0');
    return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
  };

  function weekly(list) {
    const weeks = new Map();
    for (const row of list) {
      const monday = addDays(row.date, -((new Date(toT(row.date)).getUTCDay() + 6) % 7));
      if (!weeks.has(monday)) weeks.set(monday, []);
      weeks.get(monday).push(row);
    }
    return `<div class="macro-table-wrap"><table class="macro-table activity-weeks">
      <thead><tr><th scope="col">${tr('act.week')}</th><th scope="col">${tr('act.count')}</th>
        <th scope="col">${tr('act.distance')}</th><th scope="col">${tr('act.time')}</th></tr></thead>
      <tbody>${[...weeks].sort((a, b) => b[0].localeCompare(a[0])).map(([monday, week]) => `<tr>
        <th scope="row">${esc(I18N.fmtShortDate(toT(monday)))}</th><td>${week.length}</td>
        <td>${num(sum(week, 'distance_km'), 1)} km</td><td>${clock(sum(week, 'moving_time_s'))}</td></tr>`).join('')}
      </tbody></table></div>`;
  }

  function item(row) {
    const values = [
      row.distance_km ? `${num(row.distance_km, 2)} km` : '',
      row.moving_time_s ? clock(row.moving_time_s) : '',
      row.avg_pace_s_per_km ? `${clock(row.avg_pace_s_per_km)}/km` : '',
      row.avg_hr ? `HR ${num(row.avg_hr)}` : '',
      row.calories != null ? `${num(row.calories)} kcal` : '',
    ].filter(Boolean);
    return `<li><div class="activity-head"><strong>${esc(row.name || typeName(row.type))}</strong>
        <span>${esc(typeName(row.type))} · ${esc(fmtD(row.date))}${row.start_time ? ' ' + esc(row.start_time) : ''}</span></div>
      <div class="activity-values">${esc(values.join(' · '))}</div>
      ${row.note ? `<small>${esc(row.note)}</small>` : ''}</li>`;
  }

  function render() {
    for (const button of box.querySelectorAll('[data-activity-days]')) {
      const days = +button.dataset.activityDays;
      button.textContent = tr('act.days', { n: days });
      button.classList.toggle('on', days === windowDays);
      button.setAttribute('aria-pressed', String(days === windowDays));
    }
    box.querySelector('[role="group"]').setAttribute('aria-label', tr('act.window_aria'));
    if (failed) { body.innerHTML = `<p class="muted">${tr('act.error')}</p>`; return; }
    if (!rows.length) { body.innerHTML = `<p class="muted">${tr('act.empty')}</p>`; return; }
    const list = between(addDays(today, 1 - windowDays), today);
    if (!list.length) { body.innerHTML = `<p class="muted">${tr('act.none_window')}</p>`; return; }
    const kcal = list.some(row => row.calories != null) ? ' · ' + tr('act.summary_kcal', { kcal: num(sum(list, 'calories')) }) : '';
    body.innerHTML = `<p class="activity-summary">${tr('act.summary', {
      n: list.length, km: num(sum(list, 'distance_km'), 1), time: clock(sum(list, 'moving_time_s')) })}${kcal}</p>
      ${weekly(list)}<ul class="activity-list">${list.map(item).join('')}</ul>`;
  }

  async function load() {
    try {
      const response = await api('/api/activities');
      rows = response.activities || [];
      today = response.today || toD(Date.now());
      failed = !!response.error;
    } catch {
      failed = true;
    }
    render();
  }

  // Intake beside activity for a day or a range, and the net: intake − maintenance − activity over logged days.
  function block(start, end, data) {
    if (!rows.length || !data) return '';
    const single = start === end;
    const list = between(start, end);
    const intakeDays = data.days.filter(d => d.date >= start && d.date <= end && d.kcal != null);
    const estimated = list.some(row => row.calories != null);
    const burn = !list.length ? 0 : estimated ? sum(list, 'calories') : null;
    const caption = !list.length ? tr('act.none_day')
      : `${list.length === 1 ? typeName(list[0].type) : tr('act.count') + ': ' + list.length}` +
        `${sum(list, 'distance_km') ? ` · ${num(sum(list, 'distance_km'), 2)} km` : ''}` +
        ` · ${estimated ? tr('act.estimate') : tr('act.no_estimate')}`;
    const intake = intakeDays.length ? sum(intakeDays, 'kcal') : null;

    let net = '';
    const maintenance = data.targets?.maintenance_kcal;
    if (maintenance != null) {
      const from = single ? addDays(end, -6) : start;
      const total = Math.round((toT(end) - toT(from)) / DAY) + 1;
      // A day still open has only part of its intake, so it would read as a deficit.
      const closed = data.days.filter(d => d.date >= from && d.date <= end && d.closed && d.kcal != null);
      const label = single ? tr('act.net_week', { date: fmtD(end) }) : tr('act.net_range');
      let value = tr('act.net_none');
      if (closed.length) {
        const kcal = closed.reduce((t, d) => t + d.kcal - maintenance - sum(between(d.date, d.date), 'calories'), 0);
        const perWeek = -kcal / closed.length * 7 / 7700;
        const signed = (v, digits) => (v > 0 ? '+' : v < 0 ? '−' : '') + num(Math.abs(v), digits);
        value = `<strong>${signed(Math.round(kcal), 0)} kcal</strong> · ${signed(-perWeek, 2)} ${tr('macro.kg_wk')} · ${tr('act.net_days', { n: closed.length, total })}`;
      }
      net = `<p class="activity-net">${label} (${tr('act.net_formula')}): ${value}</p>`;
    }
    return `<div class="fitness-macro-pair activity-pair">
      <div class="fitness-macro-box activity-intake"><div class="fitness-macro-top"><span>${tr('act.intake')}</span>
        <strong>${intake == null ? '—' : num(intake) + ' kcal'}</strong></div></div>
      <div class="fitness-macro-box activity-burn"><div class="fitness-macro-top"><span>${tr('act.burn')}</span>
        <strong>${burn == null ? '—' : num(burn) + ' kcal'}</strong></div>
        <div class="fitness-scale-caption">${esc(caption)}</div></div>
    </div>${net}`;
  }

  // The extra column of the range table's daily rows.
  const head = () => rows.length ? `<th scope="col">${tr('act.col')}</th>` : '';
  const cell = day => {
    if (!rows.length) return '';
    const list = between(day, day);
    return `<td>${list.some(row => row.calories != null) ? num(sum(list, 'calories')) : '—'}</td>`;
  };

  box.addEventListener('click', event => {
    const button = event.target.closest('[data-activity-days]');
    if (!button) return;
    windowDays = +button.dataset.activityDays;
    render();
  });
  window.addEventListener('defter:lang', () => { if (today) render(); });

  return { load, block, head, cell };
})();
