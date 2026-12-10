'use strict';

const loadMacros = (() => {
  const format = new Intl.NumberFormat('tr-TR', {maximumFractionDigits: 1});
  const shortDate = new Intl.DateTimeFormat('tr-TR', {day: 'numeric', month: 'short', timeZone: 'UTC'});
  const metrics = [
    ['kcal', 'Enerji', 'kcal'], ['protein_g', 'Protein', 'g'],
    ['carbs_g', 'Karbonhidrat', 'g'], ['fat_g', 'Yağ', 'g'],
  ];
  const amount = (n, unit) => n == null ? '—' : format.format(n) + ' ' + unit;
  const rows = $('#macro-rows');
  const range = $('#macro-range');
  const bodySection = $('#macro-body-section');
  const bodyMeta = $('#macro-body-meta');
  const bodyCharts = $('#macro-body-charts');
  const bodySummary = $('#macro-body-summary');
  const bodyRows = $('#macro-body-rows');
  let data, request, selectedDay, midnightTimer;
  let period = 0;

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

  function bodyChart(allBody, windowBody, {key, secondaryKey, secondaryLabel, title, unit, target}) {
    let pts = windowBody.filter(r => r[key] != null);
    let scopeNote = '';
    if (pts.length < 2) {
      const full = allBody.filter(r => r[key] != null);
      if (full.length > pts.length) {
        pts = full;
        if (period) scopeNote = 'Tümü';
      }
    }
    const secPts = secondaryKey ? (scopeNote ? allBody : windowBody).filter(r => r[secondaryKey] != null) : [];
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
    if (pts.length) legendBits.push(`<span><i class="dot-key"></i>${pts.length} ölçüm${scopeNote ? ' · ' + scopeNote : ''}</span>`);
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

  function renderBody(allBody, cutoff) {
    if (!bodySection) return;
    if (!allBody.length) {
      bodySection.hidden = true;
      return;
    }
    bodySection.hidden = false;
    const windowBody = cutoff != null ? allBody.filter(r => toT(r.date) >= cutoff) : allBody;
    const t = data.targets || {};
    bodyCharts.innerHTML =
      bodyChart(allBody, windowBody, {
        key: 'weight_kg', title: 'Kilo', unit: 'kg', target: t.weight_target_kg ?? null,
      }) +
      bodyChart(allBody, windowBody, {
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

  function drawRows(days) {
    rows.innerHTML = days.slice().reverse().map(day => {
      const open = day.date === selectedDay;
      return `<tr class="macro-day${open ? ' is-open' : ''}" data-date="${day.date}">
        <th scope="row"><button type="button" aria-expanded="${open}" aria-controls="meals-${day.date}">
          <span class="macro-arrow" aria-hidden="true">${open ? '▾' : '▸'}</span>${fmtD(day.date)}
          ${day.closed ? '' : '<small class="macro-open">Açık</small>'}</button></th>
        ${metrics.map(([key,,unit]) => `<td>${day[key] == null ? '<span aria-label="Kaydedilmedi">—</span>' : amount(day[key], unit)}</td>`).join('')}
        </tr><tr class="macro-detail" id="meals-${day.date}" ${open ? '' : 'hidden'}><td colspan="5">${open ? detail(day) : ''}</td></tr>`;
    }).join('');
  }

  function render() {
    const allDays = data.days || [];
    const allBody = data.body || [];
    const latest = allDays.length ? toT(allDays.at(-1).date) : (allBody.length ? toT(allBody.at(-1).date) : 0);
    const cutoff = period ? latest - (period - 1) * DAY : null;
    const days = cutoff != null ? allDays.filter(d => toT(d.date) >= cutoff) : allDays;
    const opened = days.filter(d => !d.closed).length;
    const t = data.targets;
    if (days.length) {
      $('#macro-coverage').textContent = `${fmtD(days[0].date)} – ${fmtD(days.at(-1).date)} · ${days.length} kayıtlı gün` +
        (opened ? ` · ${opened} gün açık` : '');
      $('#macro-charts').innerHTML = chart(days, 'kcal', 'Kalori', 'kcal', t.kcal_min, t.kcal_max, t.maintenance_kcal) +
        chart(days, 'protein_g', 'Protein', 'g', t.protein_min_g, t.protein_max_g);
      drawRows(days);
    } else {
      $('#macro-coverage').textContent = `${allBody.length} vücut ölçümü`;
      $('#macro-charts').innerHTML = '';
      rows.innerHTML = '';
    }
    renderBody(allBody, cutoff);
    for (const b of range.querySelectorAll('button')) b.setAttribute('aria-pressed', String(+b.dataset.days === period));
  }

  rows.addEventListener('click', event => {
    const tr = event.target.closest('.macro-day');
    if (!tr) return;
    const old = rows.querySelector('.is-open');
    if (old) {
      old.classList.remove('is-open');
      old.nextElementSibling.hidden = true;
      old.querySelector('button').setAttribute('aria-expanded', 'false');
      old.querySelector('.macro-arrow').textContent = '▸';
    }
    selectedDay = old === tr ? null : tr.dataset.date;
    if (selectedDay) {
      tr.classList.add('is-open');
      tr.querySelector('button').setAttribute('aria-expanded', 'true');
      tr.querySelector('.macro-arrow').textContent = '▾';
      tr.nextElementSibling.cells[0].innerHTML = detail(data.days.find(d => d.date === selectedDay));
      tr.nextElementSibling.hidden = false;
    }
  });
  range.addEventListener('click', event => {
    const button = event.target.closest('button[data-days]');
    if (button) { period = +button.dataset.days; render(); }
  });

  async function load() {
    request?.abort();
    const current = request = new AbortController();
    const status = $('#macro-status');
    $('#macro-retry').hidden = true;
    status.hidden = false;
    status.textContent = 'Makrolar yükleniyor…';
    try {
      const response = await api('/api/macros', {signal: current.signal});
      if (current.signal.aborted) return;
      data = response;
      clearTimeout(midnightTimer);
      if (data.next_midnight && data.days.some(day => !day.closed)) {
        const remaining = Date.parse(data.next_midnight) - Date.now();
        midnightTimer = setTimeout(() => { if (!$('#macros').hidden) load(); }, Math.max(1000, remaining + 100));
      }
      const empty = !(data.days && data.days.length) && !(data.body && data.body.length);
      $('#macro-content').hidden = range.hidden = empty;
      status.hidden = !empty;
      if (empty) {
        $('#macro-coverage').textContent = '';
        status.textContent = 'Gösterilecek makro kaydı yok.';
      } else {
        if (selectedDay === undefined && data.days?.length) selectedDay = data.days.at(-1).date;
        render();
      }
    } catch (error) {
      if (current.signal.aborted) return;
      $('#macro-content').hidden = range.hidden = true;
      $('#macro-coverage').textContent = '';
      status.textContent = 'Makro kayıtları yüklenemedi.';
      $('#macro-retry').hidden = false;
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !$('#macros').hidden && data?.next_midnight &&
        Date.now() >= Date.parse(data.next_midnight)) load();
  });
  $('#macro-retry').addEventListener('click', load);
  return load;
})();
