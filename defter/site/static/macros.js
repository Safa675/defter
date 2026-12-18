'use strict';

const loadMacros = (() => {
  const format = new Intl.NumberFormat('tr-TR', {maximumFractionDigits: 1});
  const shortDate = new Intl.DateTimeFormat('tr-TR', {day: 'numeric', month: 'short', timeZone: 'UTC'});
  const metrics = [
    ['kcal', 'Enerji', 'kcal'], ['protein_g', 'Protein', 'g'],
    ['carbs_g', 'Karbonhidrat', 'g'], ['fat_g', 'Yağ', 'g'],
  ];
  const amount = (n, unit) => n == null ? '—' : format.format(n) + ' ' + unit;
  const bodySection = $('#macro-body-section');
  const bodyMeta = $('#macro-body-meta');
  const bodyCharts = $('#macro-body-charts');
  const bodySummary = $('#macro-body-summary');
  const bodyRows = $('#macro-body-rows');
  const calendar = $('#fitness-calendar');
  const todayButton = $('#fitness-today');
  const clearRangeButton = $('#fitness-range-clear');
  const chartRangeBar = $('#macro-chart-range-bar');
  const chartsContainer = $('#macro-charts');
  const monthTitle = new Intl.DateTimeFormat('tr-TR', {month: 'long', year: 'numeric', timeZone: 'UTC'});
  const localDate = new Intl.DateTimeFormat('sv-SE', {timeZone: 'Europe/Istanbul'});
  const kgFormat = new Intl.NumberFormat('tr-TR', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  let data, request, selectedDay, month, midnightTimer, byDay;
  let rangeStart = null, rangeEnd = null;
  let dragAnchor = null, dragCurrent = null, suppressClick = false;
  let chartDrag = null;

  const hasRange = () => !!(rangeStart && rangeEnd && rangeStart !== rangeEnd);
  const normalizeRange = (a, b) => a <= b ? [a, b] : [b, a];
  const shortSpan = (a, b) => {
    const opts = a.slice(0, 4) === b.slice(0, 4)
      ? {day: 'numeric', month: 'short', timeZone: 'UTC'}
      : {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'};
    const f = new Intl.DateTimeFormat('tr-TR', opts);
    return `${f.format(toT(a))} – ${f.format(toT(b))}`;
  };

  function summarizeRange(startDate, endDate) {
    const t = data.targets;
    const t0 = toT(startDate), t1 = toT(endDate);
    const calendarDays = Math.round((t1 - t0) / DAY) + 1;
    const stats = Object.fromEntries(metrics.map(([key]) => [key, {count: 0, sum: 0, avg: null, min: null, max: null}]));
    const rows = [];
    let loggedDays = 0, openDays = 0, proteinHits = 0;
    for (let time = t0; time <= t1; time += DAY) {
      const ds = toD(time);
      const row = byDay.get(ds);
      if (!row) continue;
      loggedDays++;
      if (!row.closed) openDays++;
      if (t && row.protein_g != null && row.protein_g >= t.protein_min_g) proteinHits++;
      rows.push(row);
      for (const [key] of metrics) {
        const val = row[key];
        if (val == null) continue;
        const s = stats[key];
        s.count++;
        s.sum += val;
        if (s.min == null || val < s.min) s.min = val;
        if (s.max == null || val > s.max) s.max = val;
      }
    }
    for (const [key] of metrics) {
      const s = stats[key];
      s.avg = s.count ? s.sum / s.count : null;
    }
    const impliedKgPerWeek = (t?.maintenance_kcal != null && stats.kcal.avg != null)
      ? (t.maintenance_kcal - stats.kcal.avg) * 7 / 7700
      : null;
    return {startDate, endDate, calendarDays, loggedDays, openDays, proteinHits, stats, rows, impliedKgPerWeek};
  }

  function chart(days, key, title, unit, low, high, maintenance) {
    const values = days.map(d => d[key]).filter(n => n != null);
    const mean = values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
    const step = key === 'kcal' ? 1000 : 50;
    const max = Math.max(step, Math.ceil(Math.max(high, maintenance || 0, ...values) / step) * step);
    const left = 42, right = 454, top = 12, bottom = 126;
    const start = toT(days[0].date), end = toT(days.at(-1).date);
    const x = time => start === end ? (left + right) / 2 : left + (time - start) / (end - start) * (right - left);
    const y = n => bottom - (bottom - top) * n / max;
    const grid = [0, max / 2, max].map(n => `<line class="macro-grid" x1="${left}" x2="${right}" y1="${y(n)}" y2="${y(n)}"/>
      <text x="${left - 7}" y="${y(n) + 4}" text-anchor="end">${format.format(n)}</text>`).join('');
    let path = '', dots = '', previous;
    for (const d of days) {
      const time = toT(d.date), n = d[key];
      if (n == null) continue;
      path += (time - previous === DAY ? 'L' : 'M') + x(time) + ' ' + y(n) + ' ';
      previous = time;
      dots += `<circle class="${d.closed ? '' : 'macro-open-dot'}" cx="${x(time)}" cy="${y(n)}" r="${days.length > 60 ? 1.5 : 2.8}"><title>${fmtD(d.date)} · ${amount(n, unit)}${d.closed ? '' : ' · Açık'}</title></circle>`;
    }
    const labels = start === end ? [[start, 'middle']] : [[start, 'start'], [end, 'end']];
    const dates = labels.map(([time, align]) => `<text x="${x(time)}" y="147" text-anchor="${align}">${shortDate.format(time)}</text>`).join('');
    const defaultLabel = `Günlük ort.${values.length < days.length ? ` (${values.length} gün)` : ''} <strong>${mean == null ? '—' : amount(Math.round(mean), unit)}</strong>`;
    return `<section class="macro-chart macro-${key}">
      <div class="macro-chart-head"><h2>${title}</h2><span data-chart-stat="${key}" data-default-label="${esc(defaultLabel)}">${defaultLabel}</span></div>
      <svg viewBox="0 0 470 155" data-chart-key="${key}" data-chart-unit="${unit}"
        data-start-ms="${start}" data-end-ms="${end}" data-left="${left}" data-right="${right}" data-top="${top}" data-bottom="${bottom}"
        role="img" aria-label="${title}, günlük değerler. Hedef ${amount(low, unit)} – ${amount(high, unit)}.">
        ${grid}<rect class="macro-band" x="${left}" y="${y(high)}" width="${right-left}" height="${Math.max(1, y(low)-y(high))}"/>
        ${maintenance == null ? '' : `<line class="macro-maintenance" x1="${left}" x2="${right}" y1="${y(maintenance)}" y2="${y(maintenance)}"/>`}
        <rect class="macro-select-band" y="${top}" height="${bottom - top}" width="0" x="${left}" hidden/>
        <line class="macro-select-edge" data-edge="start" y1="${top}" y2="${bottom}" x1="${left}" x2="${left}" hidden/>
        <line class="macro-select-edge" data-edge="end" y1="${top}" y2="${bottom}" x1="${left}" x2="${left}" hidden/>
        <path class="macro-series" d="${path}"/>${dots}${dates}
      </svg>
      <div class="macro-legend"><span><i class="band-key"></i>Hedef ${format.format(low)}–${amount(high, unit)}</span>
        ${maintenance == null ? '' : `<span><i class="line-key"></i>Koruma ${amount(maintenance, unit)}</span>`}</div>
    </section>`;
  }

  function signedDelta(v, unit) {
    if (v == null || Math.abs(v) < 0.05) return '';
    const sign = v > 0 ? '+' : '−';
    return `${sign}${format.format(Math.abs(v))} ${unit}`;
  }

  function bodyChart(allBody, {key, secondaryKey, secondaryLabel, title, unit, target}) {
    const pts = allBody.filter(r => r[key] != null);
    const secPts = secondaryKey ? allBody.filter(r => r[secondaryKey] != null) : [];
    const allPts = pts.length ? pts : secPts;
    if (!allPts.length) {
      return `<section class="macro-chart macro-${key}">
        <div class="macro-chart-head"><h2>${title}</h2><span>Kayıt yok</span></div>
        <p class="muted macro-empty-chart">Henüz ${title.toLowerCase()} ölçümü kaydedilmemiş.</p>
      </section>`;
    }

    const nums = pts.map(p => p[key]).concat(secPts.map(p => p[secondaryKey]));
    if (target != null) nums.push(target);
    const rawMin = Math.min(...nums), rawMax = Math.max(...nums);
    const pad = Math.max(1, (rawMax - rawMin) * 0.25);
    const min = Math.floor(rawMin - pad);
    const max = Math.max(min + 2, Math.ceil(rawMax + pad));
    const mid = Math.round(((min + max) / 2) * 10) / 10;

    const times = allPts.map(p => toT(p.date)).concat(secPts.map(p => toT(p.date)));
    const start = Math.min(...times), end = Math.max(...times);
    const left = 42, right = 454, top = 12, bottom = 126;
    const x = time => start === end ? (left + right) / 2 : left + (time - start) / (end - start) * (right - left);
    const y = n => bottom - (bottom - top) * (n - min) / (max - min);

    const grid = [min, mid, max].map(n => `<line class="macro-grid" x1="${left}" x2="${right}" y1="${y(n)}" y2="${y(n)}"/>
      <text x="${left - 7}" y="${y(n) + 4}" text-anchor="end">${format.format(n)}</text>`).join('');

    let path = '', dots = '';
    for (let i = 0; i < pts.length; i++) {
      const p = pts[i], px = x(toT(p.date)), py = y(p[key]);
      path += (i === 0 ? 'M' : 'L') + px + ' ' + py + ' ';
      const tip = `${fmtD(p.date)} · ${amount(p[key], unit)}${p.note ? ' · ' + p.note : ''}`;
      dots += `<circle cx="${px}" cy="${py}" r="3.4"><title>${esc(tip)}</title></circle>`;
    }

    let secPath = '', secDots = '';
    for (let i = 0; i < secPts.length; i++) {
      const p = secPts[i], px = x(toT(p.date)), py = y(p[secondaryKey]);
      secPath += (i === 0 ? 'M' : 'L') + px + ' ' + py + ' ';
      const tip = `${fmtD(p.date)} · ${secondaryLabel} ${amount(p[secondaryKey], unit)}${p.note ? ' · ' + p.note : ''}`;
      secDots += `<circle class="macro-sec-dot" cx="${px}" cy="${py}" r="3.2"><title>${esc(tip)}</title></circle>`;
    }

    const labels = start === end ? [[start, 'middle']] : [[start, 'start'], [end, 'end']];
    const dates = labels.map(([time, align]) => `<text x="${x(time)}" y="147" text-anchor="${align}">${shortDate.format(time)}</text>`).join('');

    const latest = pts.at(-1) || secPts.at(-1);
    const latestVal = pts.length ? latest[key] : latest[secondaryKey];
    const first = pts[0];
    const delta = pts.length >= 2 ? latest[key] - first[key] : null;
    const deltaText = signedDelta(delta, unit);
    const deltaHtml = deltaText ? ` <small class="${delta < 0 ? 'macro-delta-down' : 'macro-delta-up'}">(${deltaText})</small>` : '';

    const legendBits = [];
    if (pts.length) legendBits.push(`<span><i class="dot-key"></i>${pts.length} ölçüm</span>`);
    if (target != null) legendBits.push(`<span><i class="line-key"></i>Hedef ${amount(target, unit)}</span>`);
    if (secPts.length) legendBits.push(`<span><i class="sec-key"></i>${esc(secondaryLabel)} (${secPts.length})</span>`);

    return `<section class="macro-chart macro-${key}">
      <div class="macro-chart-head"><h2>${title}</h2><span>Son (${shortDate.format(toT(latest.date))}) <strong>${amount(latestVal, unit)}</strong>${deltaHtml}</span></div>
      <svg viewBox="0 0 470 155" role="img" aria-label="${title} ölçümleri, son ${amount(latestVal, unit)}.">
        ${grid}
        ${target == null ? '' : `<line class="macro-maintenance" x1="${left}" x2="${right}" y1="${y(target)}" y2="${y(target)}"/>`}
        ${pts.length >= 2 ? `<path class="macro-series" d="${path}"/>` : ''}${dots}
        ${secPts.length >= 2 ? `<path class="macro-series macro-series-sec" d="${secPath}"/>` : ''}${secDots}
        ${dates}
      </svg>
      <div class="macro-legend">${legendBits.join('')}</div>
    </section>`;
  }

  function renderBody(allBody) {
    $('#fitness-body-empty').hidden = !!allBody.length;
    $('#fitness-body-empty').textContent = 'Henüz vücut ölçümü kaydedilmemiş.';
    bodyMeta.textContent = '';
    if (!allBody.length) {
      bodySection.hidden = true;
      return;
    }
    bodySection.hidden = false;

    const t = data.targets || {};
    bodyCharts.innerHTML =
      bodyChart(allBody, {
        key: 'weight_kg', title: 'Kilo', unit: 'kg', target: t.weight_target_kg ?? null,
      }) +
      bodyChart(allBody, {
        key: 'waist_navel_cm', secondaryKey: 'waist_natural_cm', secondaryLabel: 'Doğal bel',
        title: 'Bel (göbek)', unit: 'cm', target: t.waist_target_cm ?? null,
      });

    const wCount = allBody.filter(r => r.weight_kg != null).length;
    const waistCount = allBody.filter(r => r.waist_navel_cm != null || r.waist_natural_cm != null).length;
    bodyMeta.textContent = `${wCount} kilo · ${waistCount} bel ölçümü`;
    bodySummary.textContent = `Ölçüm geçmişi (${allBody.length} kayıt)`;
    bodyRows.innerHTML = allBody.slice().reverse().map(r => `<tr>
      <th scope="row">${fmtD(r.date)}</th>
      <td>${r.weight_kg == null ? '<span class="muted">—</span>' : amount(r.weight_kg, 'kg')}</td>
      <td>${r.waist_navel_cm == null ? '<span class="muted">—</span>' : amount(r.waist_navel_cm, 'cm')}</td>
      <td>${r.waist_natural_cm == null ? '<span class="muted">—</span>' : amount(r.waist_natural_cm, 'cm')}</td>
      <td class="macro-body-note">${esc(r.note || '')}</td>
    </tr>`).join('');
  }

  function detail(day) {
    if (!day.meals.length) {
      return `<p class="macro-detail-note">Yalnızca gün toplamı kaydedilmiş.</p>${day.note ? `<p>${esc(day.note)}</p>` : ''}`;
    }
    return '<ol class="macro-meals">' + day.meals.map(meal =>
      `<li><span class="macro-meal-num">${meal.label ? esc(meal.label) : `Öğün ${meal.meal}`}</span><div><strong>${esc(meal.items)}</strong>
        <div class="macro-meal-values">${metrics.map(([key, label, unit]) =>
          `<span>${label} <b>${amount(meal[key], unit)}</b></span>`).join('')}</div>
        ${meal.note ? `<small>${esc(meal.note)}</small>` : ''}</div></li>`).join('') + '</ol>' + (day.note ? `<p class="macro-detail-note">${esc(day.note)}</p>` : '');
  }

  function targetScale(label, value, low, high, unit, series, maintenance = 0) {
    const limit = Math.max(high * 1.22, maintenance, value ?? 0, 1);
    const x = n => 256 * n / limit;
    let summary = 'Değer kaydedilmedi';
    if (value != null) {
      if (value < low) summary = `Alt sınıra ${amount(low - value, unit)}`;
      else if (value > high) summary = `Hedefin ${amount(value - high, unit)} üstünde`;
      else summary = 'Hedef aralığında';
    }
    return `<div class="fitness-scale fitness-${series}">
      <div><span>${label}</span><strong>${amount(value, unit)}</strong></div>
      <svg viewBox="0 0 256 14" preserveAspectRatio="none" aria-hidden="true">
        <rect class="fitness-scale-base" width="256" height="8" y="3" rx="3"/>
        <rect class="fitness-scale-band" x="${x(low)}" y="1" width="${Math.max(1, x(high) - x(low))}" height="12"/>
        ${value == null ? '' : `<rect class="fitness-scale-value" width="${x(value)}" y="5" height="4" rx="2"/>
          <line class="fitness-scale-marker" x1="${x(value)}" x2="${x(value)}" y1="2" y2="12"/>`}
      </svg>
      <div class="fitness-scale-caption"><span>Hedef ${format.format(low)}–${amount(high, unit)}</span><span>${summary}</span></div>
    </div>`;
  }

  function paceText(kgPerWeek) {
    if (kgPerWeek == null) return '—';
    if (Math.abs(kgPerWeek) < 0.005) return '0,00 kg/hf';
    const sign = kgPerWeek > 0 ? '−' : '+';
    return `${sign}${kgFormat.format(Math.abs(kgPerWeek))} kg/hf`;
  }

  function renderDay() {
    const day = byDay.get(selectedDay);
    const t = data.targets;
    const isToday = selectedDay === data.today;
    clearRangeButton.hidden = true;
    todayButton.hidden = isToday && month === selectedDay.slice(0, 7);
    $('#fitness-day-title').textContent = isToday ? 'Bugün · ' + fmtD(selectedDay) : fmtD(selectedDay);
    const totals = t ? targetScale('Enerji', day?.kcal, t.kcal_min, t.kcal_max, 'kcal', 'energy', t.maintenance_kcal) +
      targetScale('Protein', day?.protein_g, t.protein_min_g, t.protein_max_g, 'g', 'protein') :
      day ? `<p>${amount(day.kcal, 'kcal')} · Protein ${amount(day.protein_g, 'g')}</p>` : '';
    const mealBlock = day ? `<div class="fitness-meal-head"><h3>Öğünler</h3>
      <span>Karbonhidrat ${amount(day.carbs_g, 'g')} · Yağ ${amount(day.fat_g, 'g')}${day.closed ? '' : ' · Açık'}</span></div>
      ${detail(day)}` : '<p class="muted fitness-empty">Bu gün için beslenme kaydı yok.</p>';
    $('#fitness-day-detail').innerHTML = totals + mealBlock;
  }

  function renderRange() {
    if (!hasRange()) {
      renderDay();
      return;
    }
    const r = summarizeRange(rangeStart, rangeEnd);
    const t = data.targets;
    clearRangeButton.hidden = false;
    todayButton.hidden = false;
    $('#fitness-day-title').textContent = `${shortSpan(r.startDate, r.endDate)} (${r.calendarDays} gün)`;

    const avgKcal = r.stats.kcal.avg != null ? Math.round(r.stats.kcal.avg) : null;
    const avgP = r.stats.protein_g.avg != null ? Math.round(r.stats.protein_g.avg * 10) / 10 : null;
    const avgC = r.stats.carbs_g.avg != null ? Math.round(r.stats.carbs_g.avg * 10) / 10 : null;
    const avgF = r.stats.fat_g.avg != null ? Math.round(r.stats.fat_g.avg * 10) / 10 : null;
    const kcalCountNote = r.stats.kcal.count !== r.loggedDays ? ` (${r.stats.kcal.count} gün)` : '';
    const pCountNote = r.stats.protein_g.count !== r.loggedDays ? ` (${r.stats.protein_g.count} gün)` : '';

    const scales = t
      ? targetScale(`Ort. Enerji${kcalCountNote}`, avgKcal, t.kcal_min, t.kcal_max, 'kcal', 'energy', t.maintenance_kcal) +
        targetScale(`Ort. Protein${pCountNote}`, avgP, t.protein_min_g, t.protein_max_g, 'g', 'protein')
      : `<p>Ort. Enerji <strong>${amount(avgKcal, 'kcal')}</strong> · Ort. Protein <strong>${amount(avgP, 'g')}</strong></p>`;

    const rangeSpanText = r.stats.kcal.min != null
      ? `${format.format(Math.round(r.stats.kcal.min))}–${format.format(Math.round(r.stats.kcal.max))} kcal`
      : '—';
    const paceClass = r.impliedKgPerWeek == null ? '' : r.impliedKgPerWeek > 0.005 ? 'range-ok' : r.impliedKgPerWeek < -0.005 ? 'range-over' : '';
    const statCards = `<div class="fitness-range-stats">
      <div class="fitness-range-stat"><span>Ort. Karbonhidrat${r.stats.carbs_g.count !== r.loggedDays ? ` (${r.stats.carbs_g.count} gün)` : ''}</span><strong>${amount(avgC, 'g')}</strong></div>
      <div class="fitness-range-stat"><span>Ort. Yağ${r.stats.fat_g.count !== r.loggedDays ? ` (${r.stats.fat_g.count} gün)` : ''}</span><strong>${amount(avgF, 'g')}</strong></div>
      <div class="fitness-range-stat"><span>Enerji min–maks</span><strong>${rangeSpanText}</strong></div>
      <div class="fitness-range-stat"><span>Tahmini hız (vs ${t ? format.format(t.maintenance_kcal) : '—'})</span><strong class="${paceClass}">${paceText(r.impliedKgPerWeek)}</strong></div>
    </div>`;

    const metaBits = [`${r.loggedDays}/${r.calendarDays} gün kayıtlı`];
    if (r.openDays) metaBits.push(`${r.openDays} gün açık`);
    if (t && r.loggedDays) metaBits.push(`${r.proteinHits}/${r.loggedDays} gün protein hedefinde`);
    if (r.stats.kcal.count) metaBits.push(`Toplam ${format.format(Math.round(r.stats.kcal.sum))} kcal`);

    const rowsHtml = r.rows.length
      ? `<details class="fitness-range-days">
          <summary>Seçili günler (${r.rows.length} kayıt)</summary>
          <div class="macro-table-wrap fitness-range-table-wrap">
            <table class="macro-table fitness-range-table">
              <thead><tr><th scope="col">Gün</th><th scope="col">kcal</th><th scope="col">P</th><th scope="col">K</th><th scope="col">Y</th></tr></thead>
              <tbody>${r.rows.map(row => `<tr data-pick-date="${row.date}" class="${row.closed ? '' : 'range-row-open'}" title="Tek gün görünümüne geç">
                <th scope="row">${shortDate.format(toT(row.date))}${row.closed ? '' : ' *'}</th>
                <td>${row.kcal == null ? '—' : format.format(Math.round(row.kcal))}</td>
                <td>${row.protein_g == null ? '—' : format.format(row.protein_g)}</td>
                <td>${row.carbs_g == null ? '—' : format.format(row.carbs_g)}</td>
                <td>${row.fat_g == null ? '—' : format.format(row.fat_g)}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
        </details>`
      : '<p class="muted fitness-empty">Bu aralıkta kayıtlı gün yok.</p>';

    $('#fitness-day-detail').innerHTML = scales + statCards +
      `<p class="fitness-range-meta">${metaBits.join(' · ')}</p>` + rowsHtml;
  }

  function syncCalendarRangeClasses() {
    const active = hasRange();
    for (const cell of calendar.querySelectorAll('button[data-date]')) {
      const d = cell.dataset.date;
      const inRange = active && d >= rangeStart && d <= rangeEnd;
      cell.classList.toggle('in-range', inRange);
      cell.classList.toggle('range-start', active && d === rangeStart);
      cell.classList.toggle('range-end', active && d === rangeEnd);
      cell.setAttribute('aria-pressed', active ? String(inRange) : String(d === selectedDay));
    }
  }

  function syncChartSelection() {
    const active = hasRange();
    if (!active) {
      chartRangeBar.hidden = true;
      for (const svg of chartsContainer.querySelectorAll('svg[data-chart-key]')) {
        svg.querySelector('.macro-select-band')?.setAttribute('hidden', '');
        for (const edge of svg.querySelectorAll('.macro-select-edge')) edge.setAttribute('hidden', '');
        const stat = svg.closest('.macro-chart')?.querySelector('[data-chart-stat]');
        if (stat) stat.innerHTML = stat.dataset.defaultLabel || '';
      }
      return;
    }
    const r = summarizeRange(rangeStart, rangeEnd);
    const avgKcal = r.stats.kcal.avg != null ? amount(Math.round(r.stats.kcal.avg), 'kcal') : '—';
    const avgP = r.stats.protein_g.avg != null ? amount(Math.round(r.stats.protein_g.avg * 10) / 10, 'g') : '—';
    const avgC = r.stats.carbs_g.avg != null ? amount(Math.round(r.stats.carbs_g.avg * 10) / 10, 'g') : '—';
    const avgF = r.stats.fat_g.avg != null ? amount(Math.round(r.stats.fat_g.avg * 10) / 10, 'g') : '—';
    chartRangeBar.hidden = false;
    chartRangeBar.innerHTML = `<span><b>${shortSpan(rangeStart, rangeEnd)}</b> (${r.loggedDays}/${r.calendarDays} gün) · Ort. <b>${avgKcal}</b> · P <b>${avgP}</b> · K <b>${avgC}</b> · Y <b>${avgF}</b>${r.impliedKgPerWeek == null ? '' : ` · ${paceText(r.impliedKgPerWeek)}`}</span><button type="button" data-clear-range>Temizle</button>`;

    const rs = toT(rangeStart), re = toT(rangeEnd);
    for (const svg of chartsContainer.querySelectorAll('svg[data-chart-key]')) {
      const key = svg.dataset.chartKey;
      const unit = svg.dataset.chartUnit;
      const cs = +svg.dataset.startMs, ce = +svg.dataset.endMs;
      const left = +svg.dataset.left, right = +svg.dataset.right;
      const band = svg.querySelector('.macro-select-band');
      const eStart = svg.querySelector('[data-edge="start"]');
      const eEnd = svg.querySelector('[data-edge="end"]');
      const stat = svg.closest('.macro-chart')?.querySelector('[data-chart-stat]');
      if (re < cs || rs > ce) {
        band?.setAttribute('hidden', '');
        eStart?.setAttribute('hidden', '');
        eEnd?.setAttribute('hidden', '');
        if (stat) stat.innerHTML = stat.dataset.defaultLabel || '';
        continue;
      }
      const xAt = time => cs === ce ? (left + right) / 2 : left + (time - cs) / (ce - cs) * (right - left);
      const x1 = xAt(Math.max(rs, cs));
      const x2 = xAt(Math.min(re, ce));
      const pad = x2 - x1 < 4 ? 3 : 0;
      const bx = Math.max(left, x1 - pad);
      const bw = Math.min(right, x2 + pad) - bx;
      band.setAttribute('x', bx);
      band.setAttribute('width', Math.max(2, bw));
      band.removeAttribute('hidden');
      eStart.setAttribute('x1', x1);
      eStart.setAttribute('x2', x1);
      eStart.removeAttribute('hidden');
      eEnd.setAttribute('x1', x2);
      eEnd.setAttribute('x2', x2);
      eEnd.removeAttribute('hidden');
      const metric = r.stats[key];
      const val = metric.avg == null ? '—' : amount(key === 'kcal' ? Math.round(metric.avg) : Math.round(metric.avg * 10) / 10, unit);
      if (stat) stat.innerHTML = `Seçili ort. (${metric.count} gün) <strong>${val}</strong>`;
    }
  }

  function clearRange() {
    rangeStart = rangeEnd = null;
    syncCalendarRangeClasses();
    syncChartSelection();
    renderDay();
  }

  function setRange(a, b) {
    const [s, e] = normalizeRange(a, b);
    if (s === e) {
      rangeStart = rangeEnd = null;
      selectedDay = s;
      syncCalendarRangeClasses();
      syncChartSelection();
      renderDay();
      return;
    }
    rangeStart = s;
    rangeEnd = e;
    syncCalendarRangeClasses();
    syncChartSelection();
    renderRange();
  }

  function moveMonth(step) {
    const cursor = new Date(toT(month + '-01'));
    cursor.setUTCMonth(cursor.getUTCMonth() + step);
    return toD(cursor).slice(0, 7);
  }

  function renderMonth() {
    const start = toT(month + '-01');
    const end = toT(moveMonth(1) + '-01');
    $('#fitness-month-title').textContent = monthTitle.format(start);
    const allDays = data.days;
    const firstMonth = allDays.length ? allDays[0].date.slice(0, 7) : data.today.slice(0, 7);
    const lastMonth = [allDays.at(-1)?.date.slice(0, 7) || '', data.today.slice(0, 7)].sort().at(-1);
    $('[data-month-step="-1"]').disabled = month <= firstMonth;
    $('[data-month-step="1"]').disabled = month >= lastMonth;
    const t = data.targets;
    const pad = (new Date(start).getUTCDay() + 6) % 7;
    const cells = Array(pad).fill('<span aria-hidden="true"></span>');
    for (let time = start; time < end; time += DAY) {
      const day = toD(time);
      const row = byDay.get(day);
      let band = '';
      if (t && row?.kcal != null) {
        if (row.kcal < t.kcal_min) band = 'under';
        else if (row.kcal <= t.kcal_max) band = 'in';
        else band = row.kcal > t.maintenance_kcal ? 'high' : 'over';
      }
      const protein = !!t && row?.protein_g != null && row.protein_g >= t.protein_min_g;
      const label = fmtD(day) + (row ? `, ${amount(row.kcal, 'kcal')}, protein ${amount(row.protein_g, 'g')}` : ', kayıt yok');
      cells.push(`<button type="button" class="fitness-cell${band ? ' fitness-' + band : ''}${row ? ' has-record' : ''}"
        data-date="${day}" aria-label="${label}" aria-pressed="${day === selectedDay}"${day === data.today ? ' aria-current="date"' : ''}>
        <span>${+day.slice(-2)}</span><small>${row?.kcal == null ? '' : format.format(Math.round(row.kcal))}</small>
        ${protein ? '<i class="fitness-protein-dot" aria-hidden="true"></i>' : ''}
      </button>`);
    }
    calendar.innerHTML = cells.join('');
    const visible = allDays.filter(day => day.date.startsWith(month));
    const trends = $('#fitness-trends');
    trends.hidden = !visible.length || !t;
    $('#macro-charts').innerHTML = trends.hidden ? '' :
      chart(visible, 'kcal', 'Enerji', 'kcal', t.kcal_min, t.kcal_max, t.maintenance_kcal) +
      chart(visible, 'protein_g', 'Protein', 'g', t.protein_min_g, t.protein_max_g);
    $('.fitness-legend').hidden = !t;
    syncCalendarRangeClasses();
    syncChartSelection();
  }

  function onCalendarPointerMove(event) {
    if (!dragAnchor) return;
    const el = document.elementFromPoint(event.clientX, event.clientY);
    const cell = el?.closest?.('button[data-date]');
    if (!cell || !calendar.contains(cell)) return;
    const date = cell.dataset.date;
    if (date === dragCurrent) return;
    dragCurrent = date;
    if (date !== dragAnchor) suppressClick = true;
    setRange(dragAnchor, date);
  }

  function endCalendarDrag() {
    if (!dragAnchor) return;
    window.removeEventListener('pointermove', onCalendarPointerMove);
    window.removeEventListener('pointerup', endCalendarDrag);
    window.removeEventListener('pointercancel', endCalendarDrag);
    dragAnchor = dragCurrent = null;
    if (suppressClick) setTimeout(() => { suppressClick = false; }, 0);
  }

  calendar.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.shiftKey || event.pointerType === 'touch') return;
    const cell = event.target.closest('button[data-date]');
    if (!cell) return;
    event.preventDefault();
    dragAnchor = dragCurrent = cell.dataset.date;
    suppressClick = false;
    window.addEventListener('pointermove', onCalendarPointerMove);
    window.addEventListener('pointerup', endCalendarDrag);
    window.addEventListener('pointercancel', endCalendarDrag);
  });

  calendar.addEventListener('click', event => {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    const cell = event.target.closest('button[data-date]');
    if (!cell) return;
    if (event.shiftKey) {
      const anchor = rangeStart || selectedDay || cell.dataset.date;
      setRange(anchor, cell.dataset.date);
      return;
    }
    selectedDay = cell.dataset.date;
    clearRange();
  });

  function chartDateFromPointer(svg, clientX) {
    const rect = svg.getBoundingClientRect();
    const vbX = ((clientX - rect.left) / rect.width) * 470;
    const left = +svg.dataset.left, right = +svg.dataset.right;
    const cs = +svg.dataset.startMs, ce = +svg.dataset.endMs;
    if (cs === ce) return toD(cs);
    const ratio = Math.max(0, Math.min(1, (vbX - left) / (right - left)));
    const ms = cs + Math.round((ratio * (ce - cs)) / DAY) * DAY;
    return toD(Math.max(cs, Math.min(ce, ms)));
  }

  function onChartPointerMove(event) {
    if (!chartDrag) return;
    const date = chartDateFromPointer(chartDrag.svg, event.clientX);
    if (date === chartDrag.current) return;
    chartDrag.current = date;
    setRange(chartDrag.anchor, date);
  }

  function endChartDrag() {
    if (!chartDrag) return;
    window.removeEventListener('pointermove', onChartPointerMove);
    window.removeEventListener('pointerup', endChartDrag);
    window.removeEventListener('pointercancel', endChartDrag);
    chartDrag = null;
  }

  chartsContainer.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.pointerType === 'touch') return;
    const svg = event.target.closest('svg[data-chart-key]');
    if (!svg) return;
    event.preventDefault();
    const anchor = chartDateFromPointer(svg, event.clientX);
    chartDrag = {svg, anchor, current: anchor};
    setRange(anchor, anchor);
    window.addEventListener('pointermove', onChartPointerMove);
    window.addEventListener('pointerup', endChartDrag);
    window.addEventListener('pointercancel', endChartDrag);
  });

  chartRangeBar.addEventListener('click', event => {
    if (event.target.closest('[data-clear-range]')) clearRange();
  });

  $('#fitness-day-detail').addEventListener('click', event => {
    const tr = event.target.closest('tr[data-pick-date]');
    if (!tr) return;
    selectedDay = tr.dataset.pickDate;
    const targetMonth = selectedDay.slice(0, 7);
    rangeStart = rangeEnd = null;
    if (targetMonth !== month) {
      month = targetMonth;
      renderMonth();
    } else {
      syncCalendarRangeClasses();
      syncChartSelection();
    }
    renderDay();
  });

  clearRangeButton.addEventListener('click', () => {
    clearRange();
    calendar.querySelector('[aria-pressed="true"]')?.focus();
  });

  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && hasRange() && !$('#fitness').hidden) clearRange();
  });

  for (const button of document.querySelectorAll('[data-month-step]')) {
    button.addEventListener('click', () => {
      month = moveMonth(+button.dataset.monthStep);
      renderMonth();
      todayButton.hidden = !hasRange() && month === data.today.slice(0, 7) && selectedDay === data.today;
      if (button.disabled) $('[data-month-step]:enabled')?.focus();
    });
  }
  todayButton.addEventListener('click', () => {
    rangeStart = rangeEnd = null;
    selectedDay = data.today;
    month = selectedDay.slice(0, 7);
    renderMonth();
    renderDay();
    calendar.querySelector('[aria-current="date"]')?.focus();
  });
  for (const button of document.querySelectorAll('[data-fitness-jump]')) {
    button.addEventListener('click', () => {
      const section = document.getElementById(button.dataset.fitnessJump);
      section.focus({ preventScroll: true });
      section.scrollIntoView({ block: 'start' });
    });
  }

  async function load() {
    request?.abort();
    const current = request = new AbortController();
    const status = $('#macro-status'), retry = $('#macro-retry'), content = $('#macro-content');
    const phase = $('#fitness-phase');
    retry.hidden = true;
    status.hidden = false;
    status.textContent = 'Beslenme kayıtları yükleniyor…';
    try {
      const response = await api('/api/macros', {signal: current.signal});
      if (current.signal.aborted) return;
      const today = response.today || localDate.format(new Date());
      if (!selectedDay || selectedDay === data?.today) selectedDay = today;
      if (!month || month === data?.today.slice(0, 7) && selectedDay === today) month = selectedDay.slice(0, 7);
      data = { ...response, today };
      byDay = new Map(data.days.map(day => [day.date, day]));
      const endDate = data.phase?.match(/\b([0-9]{4}-[0-9]{2}-[0-9]{2})(?:'[ae])?(?: tarihine)? kadar\b/i)?.[1];
      const daysLeft = endDate ? (toT(endDate) - toT(today)) / DAY : null;
      phase.textContent = (data.phase || '') + (daysLeft > 0 ? ` · ${daysLeft} gün kaldı` : '');
      phase.hidden = !data.phase;
      content.hidden = false;
      status.hidden = true;
      if (hasRange()) renderRange(); else renderDay();
      renderMonth();
      renderBody(data.body || []);
      clearTimeout(midnightTimer);
      if (data.next_midnight) {
        const remaining = Date.parse(data.next_midnight) - Date.now();
        midnightTimer = setTimeout(() => { if (!$('#fitness').hidden) load(); }, Math.max(1000, remaining + 100));
      }
    } catch (error) {
      if (current.signal.aborted) return;
      phase.hidden = content.hidden = bodySection.hidden = true;
      $('#fitness-body-empty').textContent = 'Vücut ölçümleri yüklenemedi.';
      $('#fitness-body-empty').hidden = false;
      bodyMeta.textContent = '';
      status.textContent = 'Beslenme kayıtları yüklenemedi.';
      retry.hidden = false;
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !$('#fitness').hidden && data?.next_midnight &&
        Date.now() >= Date.parse(data.next_midnight)) load();
  });
  $('#macro-retry').addEventListener('click', load);
  return load;
})();
