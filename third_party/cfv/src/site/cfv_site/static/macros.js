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
  const monthTitle = new Intl.DateTimeFormat('tr-TR', {month: 'long', year: 'numeric', timeZone: 'UTC'});
  const localDate = new Intl.DateTimeFormat('sv-SE', {timeZone: 'Europe/Istanbul'});
  let data, request, selectedDay, month, midnightTimer, byDay;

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
    return `<section class="macro-chart macro-${key}">
      <div class="macro-chart-head"><h2>${title}</h2><span>Günlük ort.${values.length < days.length ? ` (${values.length} gün)` : ''} <strong>${mean == null ? '—' : amount(Math.round(mean), unit)}</strong></span></div>
      <svg viewBox="0 0 470 155" role="img" aria-label="${title}, günlük değerler. Hedef ${amount(low, unit)} – ${amount(high, unit)}.">
        ${grid}<rect class="macro-band" x="${left}" y="${y(high)}" width="${right-left}" height="${Math.max(1, y(low)-y(high))}"/>
        ${maintenance == null ? '' : `<line class="macro-maintenance" x1="${left}" x2="${right}" y1="${y(maintenance)}" y2="${y(maintenance)}"/>`}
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

  function renderDay() {
    const day = byDay.get(selectedDay);
    const t = data.targets;
    const isToday = selectedDay === data.today;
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
  }

  calendar.addEventListener('click', event => {
    const cell = event.target.closest('button[data-date]');
    if (!cell) return;
    calendar.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
    cell.setAttribute('aria-pressed', 'true');
    selectedDay = cell.dataset.date;
    renderDay();
  });
  for (const button of document.querySelectorAll('[data-month-step]')) {
    button.addEventListener('click', () => {
      month = moveMonth(+button.dataset.monthStep);
      renderMonth();
      todayButton.hidden = month === data.today.slice(0, 7) && selectedDay === data.today;
      if (button.disabled) $('[data-month-step]:enabled')?.focus();
    });
  }
  todayButton.addEventListener('click', () => {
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
      renderDay();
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
