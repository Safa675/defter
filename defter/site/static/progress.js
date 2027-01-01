'use strict';

const loadProgress = (() => {
  const tr = (k, v) => I18N.t(k, v);
  const format = (value, unit) => value == null ? '—' : I18N.fmtNum(value, 1) + (unit ? ' ' + unit : '');
  const signed = (value, unit) => value == null ? '—'
    : (value > 0 ? '+' : value < 0 ? '−' : '') + I18N.fmtNum(Math.abs(value), 1) + (unit ? ' ' + unit : '');
  const status = $('#progress-status'), retry = $('#progress-retry'), content = $('#progress-content');
  const before = $('#progress-before'), after = $('#progress-after');
  const tapeKeys = [['arm_cm', 'prog.col.arm'], ['chest_cm', 'prog.col.chest'], ['thigh_cm', 'prog.col.thigh'], ['shoulders_cm', 'prog.col.shoulders']];
  let request, cache = null, checkins = [];

  function estimates(list) {
    $('#progress-estimates-block').hidden = !list.length;
    if (!list.length) return;
    const low = Math.min(0, ...list.map(row => row.low_kg));
    const high = Math.max(0, ...list.map(row => row.high_kg));
    const x = value => 256 * (value - low) / ((high - low) || 1);
    $('#progress-estimates').innerHTML = list.slice().reverse().map(row => {
      const detail = [row.method, row.basis, row.note].filter(Boolean).map(esc).join(' · ');
      const rangeText = tr('prog.range_between', { lo: signed(row.low_kg), hi: signed(row.high_kg) });
      return `<article class="progress-estimate">
        <header>
          <strong>${fmtD(row.from)} – ${fmtD(row.to)}</strong>
          <span class="progress-tag">${tr('prog.estimate_tag')}</span>
          ${row.resolved ? '' : `<span class="progress-tag progress-unresolved">${tr('prog.unresolved')}</span>`}
        </header>
        <p class="progress-estimate-value">${signed(row.change_kg, 'kg')}
          <span>(${rangeText})</span></p>
        <svg viewBox="0 0 256 14" preserveAspectRatio="none" role="img" aria-label="${esc(signed(row.change_kg, 'kg') + ', ' + rangeText)}">
          <rect class="progress-base" width="256" height="8" y="3" rx="3"/>
          <rect class="progress-range" x="${x(row.low_kg)}" y="1" width="${Math.max(2, x(row.high_kg) - x(row.low_kg))}" height="12"/>
          <line class="progress-zero" x1="${x(0)}" x2="${x(0)}" y1="0" y2="14"/>
          <line class="progress-point" x1="${x(row.change_kg)}" x2="${x(row.change_kg)}" y1="2" y2="12"/>
        </svg>
        <p class="muted">${detail}</p>
      </article>`;
    }).join('');
  }

  // "Incline bench (~15°)" is a variation of "Incline bench": same chart, marked as not like-for-like.
  const liftFamily = name => name.replace(/\s*\([^)]*\)$/, '');
  const liftSet = row => `${format(row.weight_kg, 'kg')} × ${row.reps}`;
  const isBodyweight = row => /vücut ağırlığı|bodyweight/i.test(row.lift);
  // A solid point is a single rep of the main variation. Anything else is an estimate or a variation.
  const isSoft = row => row.reps > 1 || row.lift !== liftFamily(row.lift);

  function liftFamilies(sets) {
    const families = new Map();
    for (const row of sets) {
      const name = liftFamily(row.lift);
      if (!families.has(name)) families.set(name, new Map());
      const days = families.get(name), kept = days.get(row.date);
      const score = isBodyweight(row) ? 'reps' : 'e1rm_kg';
      if (!kept || (row[score] ?? 0) > (kept[score] ?? 0)) days.set(row.date, row);
    }
    return [...families].map(([name, days]) => ({ name, rows: [...days.values()] }));
  }

  function liftReadout(row) {
    const estimate = row.reps > 1 ? ` ≈ ${format(row.e1rm_kg, 'kg')} ${tr('prog.one_rm')}` : '';
    return [`${fmtD(row.date)}: ${liftSet(row)}${estimate}`, row.lift === liftFamily(row.lift) ? '' : row.lift, row.note]
      .filter(Boolean).join(' · ');
  }

  function liftChart({ name, rows }, index, start, end) {
    const values = rows.map(row => row.e1rm_kg);
    const low = Math.min(...values), high = Math.max(...values), pad = Math.max(2, (high - low) * 0.25);
    const min = Math.floor(low - pad), max = Math.ceil(high + pad);
    const left = 42, right = 454, top = 12, bottom = 126;
    const x = row => left + (toT(row.date) - start) / ((end - start) || 1) * (right - left);
    const y = value => bottom - (bottom - top) * (value - min) / (max - min);
    const grid = [min, Math.round((min + max) / 2), max].map(value => `<line class="macro-grid" x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}"/>
      <text x="${left - 7}" y="${y(value) + 4}" text-anchor="end">${I18N.fmtNum(value, 0)}</text>`).join('');

    // Soft points between two real singles stand alone, so an estimate never bends the tested line.
    const firstHard = rows.findIndex(row => !isSoft(row)), lastHard = rows.findLastIndex(row => !isSoft(row));
    const joined = rows.filter((row, i) => !isSoft(row) || firstHard < 0 || i < firstHard || i > lastHard);
    const lines = joined.slice(1).map((row, i) => {
      const from = joined[i], dashed = isSoft(from) || isSoft(row);
      return `<line class="macro-series${dashed ? ' progress-lift-dashed' : ''}" x1="${x(from)}" y1="${y(from.e1rm_kg)}" x2="${x(row)}" y2="${y(row.e1rm_kg)}"/>`;
    }).join('');
    const dots = rows.map((row, i) => `<circle data-lift-point="${i}" cx="${x(row)}" cy="${y(row.e1rm_kg)}" r="4"${isSoft(row) ? ' class="macro-open-dot"' : ''}/>`).join('');
    const first = rows[0], latest = rows.at(-1);
    const label = (row, anchor) => `<text class="progress-lift-label" x="${x(row)}" y="${y(row.e1rm_kg) - 9}" text-anchor="${anchor}">${I18N.fmtNum(row.e1rm_kg, 1)}</text>`;
    const change = first.lift === latest.lift ? ` <small>(${signed(latest.e1rm_kg - first.e1rm_kg, 'kg')})</small>` : '';
    return `<section class="macro-chart progress-lift-chart" data-lift-chart="${index}">
      <div class="macro-chart-head"><h4>${esc(name)}</h4><span>${tr('body.latest')} (${I18N.fmtShortDate(toT(latest.date))}) <strong>${format(latest.e1rm_kg, 'kg')}</strong>${change}</span></div>
      <svg viewBox="0 0 470 155" role="img" aria-label="${esc(`${name}: ${rows.map(row => `${fmtD(row.date)} ${format(row.e1rm_kg, 'kg')}`).join(', ')}`)}">
        ${grid}${lines}${dots}${label(first, x(first) < 80 ? 'start' : 'middle')}${label(latest, x(latest) > 420 ? 'end' : 'middle')}
        <text x="${left}" y="147">${I18N.fmtShortDate(start)}</text><text x="${right}" y="147" text-anchor="end">${I18N.fmtShortDate(end)}</text>
      </svg>
      <p class="progress-lift-readout muted">${esc(liftReadout(latest))}</p>
    </section>`;
  }

  function liftTile({ name, rows }) {
    const best = rows.reduce((top, row) => (isBodyweight(row) ? row.reps > top.reps : row.e1rm_kg > top.e1rm_kg) ? row : top);
    const value = isBodyweight(best) ? tr('prog.reps', { n: best.reps }) : liftSet(best);
    return `<li><span>${esc(isBodyweight(best) ? name : best.lift)}</span><strong>${value}</strong>
      <small>${fmtD(best.date)}${best.note ? ' · ' + esc(best.note) : ''}</small></li>`;
  }

  let charted = [];
  function lifts(sets) {
    $('#progress-lifts-block').hidden = !sets.length;
    if (!sets.length) return;
    const families = liftFamilies(sets);
    const plotted = ({ rows }) => rows.length > 1 && rows.every(row => row.e1rm_kg != null && !isBodyweight(row));
    charted = families.filter(plotted).sort((a, b) => b.rows.length - a.rows.length || a.name.localeCompare(b.name));
    const times = charted.flatMap(({ rows }) => rows.map(row => toT(row.date)));
    const start = Math.min(...times), end = Math.max(...times);
    $('#progress-lift-charts').innerHTML = charted.map((family, i) => liftChart(family, i, start, end)).join('');
    const tiles = families.filter(family => !plotted(family));
    $('#progress-lift-others').hidden = !tiles.length;
    $('#progress-lift-tiles').innerHTML = tiles.map(liftTile).join('');
    $('#progress-lift-history').textContent = tr('prog.lift_history', { n: sets.length });
    $('#progress-lifts').innerHTML = sets.slice().reverse().map(row => `<tr>
      <th scope="row">${fmtD(row.date)}</th><td>${esc(row.lift)}</td><td>${liftSet(row)}</td>
      <td>${isBodyweight(row) ? '—' : format(row.e1rm_kg, 'kg')}</td>
      <td class="macro-body-note">${esc(row.note)}</td></tr>`).join('');
  }

  // The nearest record follows the pointer; leaving the chart returns to the latest one.
  function pointLift(event) {
    const section = event.target.closest('[data-lift-chart]');
    if (!section) return;
    const { rows } = charted[+section.dataset.liftChart];
    const dots = [...section.querySelectorAll('[data-lift-point]')];
    const leaving = event.type === 'pointerout';
    if (leaving && section.contains(event.relatedTarget)) return;
    const distance = dot => {
      const box = dot.getBoundingClientRect();
      return Math.hypot(box.x + box.width / 2 - event.clientX, box.y + box.height / 2 - event.clientY);
    };
    const near = leaving ? dots.at(-1) : dots.reduce((best, dot) => distance(dot) < distance(best) ? dot : best);
    dots.forEach(dot => dot.classList.toggle('progress-lift-on', !leaving && dot === near));
    section.querySelector('.progress-lift-readout').textContent = liftReadout(rows[+near.dataset.liftPoint]);
  }

  function tape(list) {
    const rows = list.filter(row => row.weight_kg != null || row.waist_navel_cm != null
      || tapeKeys.some(([key]) => row[key] != null));
    $('#progress-tape-block').hidden = !rows.length;
    if (!rows.length) return;
    const moves = tapeKeys.map(([key, labelKey]) => {
      const seen = rows.filter(row => row[key] != null);
      return seen.length > 1 ? `${tr(labelKey).toLowerCase()} ${signed(seen.at(-1)[key] - seen[0][key], 'cm')}` : null;
    }).filter(Boolean);
    $('#progress-tape-summary').textContent = moves.length
      ? tr('prog.tape_first_last') + moves.join(' · ') : tr('prog.tape_need_two');
    $('#progress-tape').innerHTML = rows.slice().reverse().map(row => `<tr>
      <td>${fmtD(row.date)}</td><td>${format(row.weight_kg, 'kg')}</td><td>${format(row.waist_navel_cm, 'cm')}</td>
      ${tapeKeys.map(([key]) => `<td>${format(row[key], 'cm')}</td>`).join('')}
      <td>${esc(row.note) || '—'}</td></tr>`).join('');
  }

  function figure(row) {
    const body = [row.weight_kg != null && format(row.weight_kg, 'kg'),
      row.waist_navel_cm != null && `${tr('prog.waist_short')} ${format(row.waist_navel_cm, 'cm')}`].filter(Boolean).join(' · ');
    const picture = row.photo_available
      ? `<img src="/api/progress/photo?name=${encodeURIComponent(row.photo)}" alt="${esc(fmtD(row.date))}" loading="lazy">`
      : `<div class="progress-missing">${tr('prog.photo_missing')}</div>`;
    return `<figure>${picture}<figcaption><strong>${fmtD(row.date)}</strong>${body ? '<span>' + body + '</span>' : ''}
      ${row.note ? '<span>' + esc(row.note) + '</span>' : ''}</figcaption></figure>`;
  }

  function compare() {
    const rows = [checkins.find(row => row.date === before.value), checkins.find(row => row.date === after.value)];
    const flagged = rows.filter(row => row?.comparable === false);
    const warning = $('#progress-photo-warning');
    warning.hidden = !flagged.length;
    warning.textContent = flagged.length ? tr('prog.uncomparable_warn') : '';
    $('#progress-compare').innerHTML = rows.map(row => row ? figure(row) : '').join('');
  }

  function photos(list, preserveSelection = false) {
    const withPhoto = list.filter(row => row.photo);
    $('#progress-photos-block').hidden = !withPhoto.length;
    if (!withPhoto.length) return;
    const prevBefore = before.value, prevAfter = after.value;
    const options = withPhoto.map(row => `<option value="${esc(row.date)}">${esc(fmtD(row.date))}${
      row.comparable === false ? ' ' + tr('prog.uncomparable') : ''}</option>`).join('');
    before.innerHTML = after.innerHTML = options;
    if (preserveSelection && prevBefore && prevAfter) {
      before.value = prevBefore;
      after.value = prevAfter;
    } else {
      const usable = withPhoto.filter(row => row.comparable !== false);
      const pair = usable.length > 1 ? usable : withPhoto;
      before.value = pair[0].date;
      after.value = pair.at(-1).date;
    }
    compare();
  }

  function render(preservePhotos = false) {
    if (!cache) return;
    checkins = cache.checkins;
    if (!checkins.length && !cache.sets.length && !cache.estimates.length) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('prog.empty');
      return;
    }
    estimates(cache.estimates);
    lifts(cache.sets);
    tape(checkins);
    photos(checkins, preservePhotos);
    content.hidden = false;
    status.hidden = true;
  }

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    const hadCache = Boolean(cache);
    retry.hidden = true;
    if (!hadCache) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('prog.loading');
    }
    try {
      const data = await api('/api/progress', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      render(hadCache);
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('prog.error');
      retry.hidden = false;
    }
  }

  for (const type of ['pointermove', 'pointerdown', 'pointerout']) $('#progress-lift-charts').addEventListener(type, pointLift);
  retry.addEventListener('click', () => load());
  before.addEventListener('change', compare);
  after.addEventListener('change', compare);
  window.addEventListener('defter:lang', () => { if (cache) render(true); });
  return load;
})();
