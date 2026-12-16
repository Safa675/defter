'use strict';

const loadBloodPressure = (() => {
  const bands = { normal: 'Normal', elevated: 'Yükselmiş', stage_1: 'Evre 1', stage_2: 'Evre 2' };
  const bandSource = 'https://professional.heart.org/en/science-news/2025-high-blood-pressure-guideline/top-things-to-know';
  const number = new Intl.NumberFormat('tr-TR', { maximumFractionDigits: 1 });
  const shortDate = new Intl.DateTimeFormat('tr-TR', { day: 'numeric', month: 'short', timeZone: 'UTC' });
  const format = value => value == null ? '—' : number.format(value);
  const pressure = row => row.systolic == null ? '—' : format(row.systolic) + ' / ' + format(row.diastolic);
  const pulse = row => row.pulse == null ? 'Nabız —' : 'Nabız ' + format(row.pulse) + ' bpm';
  const status = $('#bp-status'), content = $('#bp-content'), retry = $('#bp-retry'), plot = $('#bp-plot');
  let request, days = [];

  function card(title, row, detail) {
    return `<section class="bp-card">
      <h2>${title}</h2>
      <p class="bp-value">${pressure(row)} <span>mmHg</span></p>
      <p>${pulse(row)}</p>
      ${detail}
    </section>`;
  }

  function chart() {
    const width = plot.clientWidth;
    if (!width || !days.length) return;
    const left = 33, right = width - 18, top = 12, bottom = 178;
    const samples = days.map(day => ({ ...day, time: toT(day.date) }));
    const first = samples[0].time, last = samples.at(-1).time;
    const low = Math.floor(samples.reduce((min, row) => Math.min(min, row.diastolic), 80) / 10) * 10 - 5;
    const high = Math.ceil(samples.reduce((max, row) => Math.max(max, row.systolic), 130) / 10) * 10 + 5;
    const x = time => first === last ? (left + right) / 2 : left + (time - first) / (last - first) * (right - left);
    const y = value => bottom - (value - low) / (high - low) * (bottom - top);
    const references = [80, 120, 130].map(value =>
      `<line class="bp-guide" x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}"/>
       <text x="${left - 7}" y="${y(value) + 4}" text-anchor="end">${value}</text>`).join('');
    const lines = ['systolic', 'diastolic'].map(key => {
      const points = samples.map(row => [x(row.time), y(row[key])]);
      const dots = points.map(([cx, cy], i) =>
        `<circle cx="${cx}" cy="${cy}" r="3"><title>${fmtD(samples[i].date)} · ${format(samples[i][key])} mmHg</title></circle>`).join('');
      return `<g class="bp-${key}"><polyline points="${points.map(p => p.join(',')).join(' ')}"/>${dots}</g>`;
    }).join('');
    const ticks = first === last ? [first] : width >= 520 && last - first > 2 * DAY
      ? [first, first + Math.floor((last - first) / DAY / 2) * DAY, last] : [first, last];
    const labels = ticks.map((time, i) => {
      const anchor = ticks.length === 1 || i === 1 && ticks.length === 3 ? 'middle' : i === 0 ? 'start' : 'end';
      return `<text x="${x(time)}" y="201" text-anchor="${anchor}">${shortDate.format(time)}</text>`;
    }).join('');
    plot.innerHTML = `<svg viewBox="0 0 ${width} 210" role="img"
      aria-label="Sistolik ve diyastolik günlük ortalamaların zaman içindeki değişimi">
      ${references}<line class="macro-grid" x1="${left}" x2="${right}" y1="${bottom}" y2="${bottom}"/>
      ${lines}${labels}</svg>`;
  }

  function history(data) {
    return data.days.slice().reverse().map((day, index) => {
      const sessions = day.sessions.map(session => {
        const { first_reading, count, start_time, end_time } = session;
        const time = start_time ? (start_time === end_time ? start_time : start_time + '–' + end_time) : 'Saat belirtilmemiş';
        const rows = data.readings.slice(first_reading, first_reading + count).map(row => `<tr>
          <td>${esc(row.time || '—')}</td><td>${pressure(row)}</td><td>${format(row.pulse)}</td>
          <td>${[row.arm, row.posture, row.note].filter(Boolean).map(esc).join(' · ') || '—'}</td>
        </tr>`).join('');
        return `<tbody>
          <tr class="bp-session"><th scope="rowgroup" colspan="4">${esc(time)} · Oturum ort. ${pressure(session)} mmHg · ${pulse(session)}</th></tr>
          ${rows}
        </tbody>`;
      }).join('');
      return `<details class="bp-day"${index === 0 ? ' open' : ''}>
        <summary><strong>${fmtD(day.date)}</strong><span>${day.count} ölçüm · Gün ort. ${pressure(day)} mmHg · ${pulse(day)}</span></summary>
        <div class="macro-table-wrap"><table class="macro-table bp-table" aria-label="${fmtD(day.date)} ölçümleri">
          <thead><tr><th scope="col">Saat</th><th scope="col">SYS / DIA</th><th scope="col">Nabız</th><th scope="col">Not</th></tr></thead>
          ${sessions}
        </table></div>
      </details>`;
    }).join('');
  }

  async function load() {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = content.hidden = true;
    status.hidden = false;
    status.textContent = 'Tansiyon kayıtları yükleniyor…';
    try {
      const data = await api('/api/bp', { signal: current.signal });
      if (current.signal.aborted) return;
      const latest = data.readings.at(-1);
      if (!latest) {
        status.textContent = 'Henüz tansiyon ölçümü kaydedilmemiş.';
        return;
      }
      days = data.days;
      const badge = `<span class="bp-band bp-band-${esc(data.reference_band)}">${esc(bands[data.reference_band])}</span>`;
      $('#bp-cards').innerHTML = card('Son ölçüm', latest,
        `<p class="muted">${fmtD(latest.date)} ${esc(latest.time || '')}</p>
         <a class="bp-reference" href="${bandSource}" target="_blank" rel="noreferrer" aria-label="AHA tansiyon referans aralıkları">${badge} <span>AHA referansı</span></a>`) +
        [[7, data.rolling['7d']], [30, data.rolling['30d']]].map(([n, row]) =>
          card(n + ' günlük ortalama', row, `<p class="muted">${row.count} ölçüm</p>`)).join('');
      $('#bp-history').innerHTML = history(data);
      content.hidden = false;
      status.hidden = true;
      chart();
    } catch (error) {
      if (current.signal.aborted) return;
      status.textContent = 'Tansiyon kayıtları yüklenemedi.';
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', load);
  new ResizeObserver(chart).observe(plot);
  return load;
})();
