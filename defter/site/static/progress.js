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

  function spark(points) {
    if (points.length < 2) return '';
    const values = points.map(point => point.e1rm_kg);
    const low = Math.min(...values), high = Math.max(...values);
    const first = toT(points[0].date), last = toT(points.at(-1).date);
    const x = point => 100 * (toT(point.date) - first) / ((last - first) || 1);
    const y = point => 18 - 16 * (point.e1rm_kg - low) / ((high - low) || 1);
    return `<svg class="progress-spark" viewBox="0 0 100 20" preserveAspectRatio="none" aria-hidden="true">
      <polyline points="${points.map(point => x(point) + ',' + y(point)).join(' ')}"/></svg>`;
  }

  function lifts(list) {
    $('#progress-lifts-block').hidden = !list.length;
    $('#progress-lifts').innerHTML = list.map(row => `<tr>
      <td>${esc(row.lift)}</td>
      <td>${format(row.first.e1rm_kg, 'kg')}</td>
      <td>${format(row.best.e1rm_kg, 'kg')}</td>
      <td>${format(row.latest.e1rm_kg, 'kg')}<br><small class="muted">${fmtD(row.latest.date)}</small></td>
      <td>${row.points.length > 1 ? signed(row.change_kg, 'kg') : '—'}</td>
      <td>${spark(row.points)}</td>
    </tr>`).join('');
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
    if (!checkins.length && !cache.lifts.length && !cache.estimates.length) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('prog.empty');
      return;
    }
    estimates(cache.estimates);
    lifts(cache.lifts);
    tape(checkins);
    photos(checkins, preservePhotos);
    content.hidden = false;
    status.hidden = true;
  }

  async function load() {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = content.hidden = true;
    status.hidden = false;
    status.textContent = tr('prog.loading');
    try {
      const data = await api('/api/progress', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      render(false);
    } catch (error) {
      if (current.signal.aborted) return;
      status.textContent = tr('prog.error');
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', load);
  before.addEventListener('change', compare);
  after.addEventListener('change', compare);
  window.addEventListener('defter:lang', () => { if (cache) render(true); });
  return load;
})();
