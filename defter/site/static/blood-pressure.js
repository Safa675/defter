'use strict';

const loadBloodPressure = (() => {
  const bandSource = 'https://professional.heart.org/en/science-news/2025-high-blood-pressure-guideline/top-things-to-know';
  const tr = (k, v) => I18N.t(k, v);
  const format = value => value == null ? '—' : I18N.fmtNum(value, 1);
  const pressure = row => row.systolic == null ? '—' : format(row.systolic) + ' / ' + format(row.diastolic);
  const pulse = row => row.pulse == null ? `${tr('bp.pulse')} —` : `${tr('bp.pulse')} ${format(row.pulse)} bpm`;
  const status = $('#bp-status'), content = $('#bp-content'), retry = $('#bp-retry'), plot = $('#bp-plot');
  let request, cache = null, days = [];

  function pulseBand(bpm) {
    if (bpm == null) return null;
    if (bpm < 50) return 'low';
    if (bpm < 60) return 'athletic';
    if (bpm <= 75) return 'good';
    if (bpm < 90) return 'upper';
    if (bpm < 100) return 'high_normal';
    return 'tachycardia';
  }

  function card(title, row, detail) {
    const pBand = pulseBand(row.pulse);
    const pBadge = pBand
      ? `<span class="bp-band bp-pband-${pBand}">${esc(tr('bp.pband.' + pBand))}</span>`
      : '';
    const pVal = row.pulse == null ? '—' : format(row.pulse);
    return `<section class="bp-card">
      <h2>${title}</h2>
      <p class="bp-value">${pressure(row)} <span>mmHg</span></p>
      <p class="bp-pulse-row"><span class="bp-pulse-label">${tr('bp.pulse')}</span> <strong class="bp-pulse-val">${pVal}</strong> <span>bpm</span> ${pBadge}</p>
      ${detail}
    </section>`;
  }

  function chart() {
    const width = plot.clientWidth;
    if (!width || !days.length) return;
    const left = 33, right = width - 18, top = 12, bottom = 178;
    const samples = days.map(day => ({ ...day, time: toT(day.date) }));
    const first = samples[0].time, last = samples.at(-1).time;
    const low = Math.floor(samples.reduce((min, row) => Math.min(min, row.diastolic, row.pulse ?? Infinity), 60) / 10) * 10 - 5;
    const high = Math.ceil(samples.reduce((max, row) => Math.max(max, row.systolic, row.pulse ?? -Infinity), 130) / 10) * 10 + 5;
    const x = time => first === last ? (left + right) / 2 : left + (time - first) / (last - first) * (right - left);
    const y = value => bottom - (value - low) / (high - low) * (bottom - top);
    const references = [60, 80, 100, 120, 130].filter(v => v >= low && v <= high).map(value =>
      `<line class="bp-guide" x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}"/>
       <text x="${left - 7}" y="${y(value) + 4}" text-anchor="end">${value}</text>`).join('');
    const lines = [
      ['systolic', 'mmHg'],
      ['diastolic', 'mmHg'],
      ['pulse', 'bpm'],
    ].map(([key, unit]) => {
      const valid = samples.filter(row => row[key] != null);
      if (!valid.length) return '';
      const points = valid.map(row => [x(row.time), y(row[key])]);
      const dots = points.map(([cx, cy], i) =>
        `<circle cx="${cx}" cy="${cy}" r="3"><title>${fmtD(valid[i].date)} · ${format(valid[i][key])} ${unit}</title></circle>`).join('');
      const poly = points.length >= 2 ? `<polyline points="${points.map(p => p.join(',')).join(' ')}"/>` : '';
      return `<g class="bp-${key}">${poly}${dots}</g>`;
    }).join('');
    const ticks = first === last ? [first] : width >= 520 && last - first > 2 * DAY
      ? [first, first + Math.floor((last - first) / DAY / 2) * DAY, last] : [first, last];
    const labels = ticks.map((time, i) => {
      const anchor = ticks.length === 1 || i === 1 && ticks.length === 3 ? 'middle' : i === 0 ? 'start' : 'end';
      return `<text x="${x(time)}" y="201" text-anchor="${anchor}">${I18N.fmtShortDate(time)}</text>`;
    }).join('');
    plot.innerHTML = `<svg viewBox="0 0 ${width} 210" role="img"
      aria-label="${esc(tr('bp.chart_title'))}">
      ${references}<line class="macro-grid" x1="${left}" x2="${right}" y1="${bottom}" y2="${bottom}"/>
      ${lines}${labels}</svg>`;
  }

  function history(data) {
    return data.days.slice().reverse().map((day, index) => {
      const sessions = day.sessions.map(session => {
        const { first_reading, count, start_time, end_time } = session;
        const time = start_time ? (start_time === end_time ? start_time : start_time + '–' + end_time) : tr('bp.no_time');
        const rows = data.readings.slice(first_reading, first_reading + count).map(row => `<tr>
          <td>${esc(row.time || '—')}</td><td>${pressure(row)}</td><td>${format(row.pulse)}</td>
          <td>${[row.arm, row.posture, row.note].filter(Boolean).map(esc).join(' · ') || '—'}</td>
        </tr>`).join('');
        return `<tbody>
          <tr class="bp-session"><th scope="rowgroup" colspan="4">${esc(time)} · ${tr('bp.session_avg')} ${pressure(session)} mmHg · ${pulse(session)}</th></tr>
          ${rows}
        </tbody>`;
      }).join('');
      return `<details class="bp-day"${index === 0 ? ' open' : ''}>
        <summary><strong>${fmtD(day.date)}</strong><span>${tr('bp.readings_n', { n: day.count })} · ${tr('bp.day_avg')} ${pressure(day)} mmHg · ${pulse(day)}</span></summary>
        <div class="macro-table-wrap"><table class="macro-table bp-table" aria-label="${fmtD(day.date)}">
          <thead><tr><th scope="col">${tr('bp.col.time')}</th><th scope="col">SYS / DIA</th><th scope="col">${tr('bp.pulse')}</th><th scope="col">${tr('bp.col.note')}</th></tr></thead>
          ${sessions}
        </table></div>
      </details>`;
    }).join('');
  }

  function render() {
    if (!cache) return;
    const latest = cache.readings.at(-1);
    if (!latest) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('bp.empty');
      return;
    }
    days = cache.days;
    const bandLabel = tr('bp.band.' + cache.reference_band);
    const badge = `<span class="bp-band bp-band-${esc(cache.reference_band)}">${esc(bandLabel)}</span>`;
    $('#bp-cards').innerHTML = card(tr('bp.latest'), latest,
      `<p class="muted">${fmtD(latest.date)} ${esc(latest.time || '')}</p>
       <a class="bp-reference" href="${bandSource}" target="_blank" rel="noreferrer">${badge} <span>${tr('bp.aha_ref')}</span></a>`) +
      [[7, cache.rolling['7d']], [30, cache.rolling['30d']]].map(([n, row]) =>
        card(tr('bp.avg_n', { n }), row, `<p class="muted">${tr('bp.readings_n', { n: row.count })}</p>`)).join('');
    $('#bp-history').innerHTML = history(cache);
    content.hidden = false;
    status.hidden = true;
    chart();
  }

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = true;
    if (!cache) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('bp.loading');
    }
    try {
      const data = await api('/api/bp', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      render();
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('bp.error');
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', () => load());
  new ResizeObserver(chart).observe(plot);
  window.addEventListener('defter:lang', () => { if (cache) render(); });
  return load;
})();
