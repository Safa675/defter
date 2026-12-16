'use strict';

const loadProgress = (() => {
  const number = new Intl.NumberFormat('tr-TR', { maximumFractionDigits: 1 });
  const shortDate = new Intl.DateTimeFormat('tr-TR', { day: 'numeric', month: 'short', year: '2-digit', timeZone: 'UTC' });
  const format = (value, unit) => value == null ? '—' : number.format(value) + (unit ? ' ' + unit : '');
  const signed = (value, unit) => value == null ? '—'
    : (value > 0 ? '+' : value < 0 ? '−' : '') + number.format(Math.abs(value)) + (unit ? ' ' + unit : '');
  const status = $('#progress-status'), retry = $('#progress-retry'), content = $('#progress-content');
  const before = $('#progress-before'), after = $('#progress-after');
  const tapeColumns = [['arm_cm', 'kol'], ['chest_cm', 'göğüs'], ['thigh_cm', 'uyluk'], ['shoulders_cm', 'omuz']];
  let request, checkins = [];

  function estimates(list) {
    $('#progress-estimates-block').hidden = !list.length;
    if (!list.length) return;
    const low = Math.min(0, ...list.map(row => row.low_kg));
    const high = Math.max(0, ...list.map(row => row.high_kg));
    const x = value => 256 * (value - low) / ((high - low) || 1);
    $('#progress-estimates').innerHTML = list.slice().reverse().map(row => {
      const detail = [row.method, row.basis, row.note].filter(Boolean).map(esc).join(' · ');
      const summary = `${signed(row.change_kg, 'kg')}, aralık ${signed(row.low_kg)} ile ${signed(row.high_kg)} kg`;
      return `<article class="progress-estimate">
        <header>
          <strong>${fmtD(row.from)} – ${fmtD(row.to)}</strong>
          <span class="progress-tag">Tahmin</span>
          ${row.resolved ? '' : '<span class="progress-tag progress-unresolved">Sıfırdan ayırt edilemiyor</span>'}
        </header>
        <p class="progress-estimate-value">${signed(row.change_kg, 'kg')}
          <span>(${signed(row.low_kg)} ile ${signed(row.high_kg)} arası)</span></p>
        <svg viewBox="0 0 256 14" preserveAspectRatio="none" role="img" aria-label="${esc(summary)}">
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
      || tapeColumns.some(([key]) => row[key] != null));
    $('#progress-tape-block').hidden = !rows.length;
    if (!rows.length) return;
    const moves = tapeColumns.map(([key, label]) => {
      const seen = rows.filter(row => row[key] != null);
      return seen.length > 1 ? `${label} ${signed(seen.at(-1)[key] - seen[0][key], 'cm')}` : null;
    }).filter(Boolean);
    $('#progress-tape-summary').textContent = moves.length
      ? 'İlk ölçümden son ölçüme: ' + moves.join(' · ') : 'Karşılaştırmak için aynı bölgeden en az iki ölçüm gerekir.';
    $('#progress-tape').innerHTML = rows.slice().reverse().map(row => `<tr>
      <td>${fmtD(row.date)}</td><td>${format(row.weight_kg, 'kg')}</td><td>${format(row.waist_navel_cm, 'cm')}</td>
      ${tapeColumns.map(([key]) => `<td>${format(row[key], 'cm')}</td>`).join('')}
      <td>${esc(row.note) || '—'}</td></tr>`).join('');
  }

  function figure(row) {
    const body = [row.weight_kg != null && format(row.weight_kg, 'kg'),
      row.waist_navel_cm != null && 'bel ' + format(row.waist_navel_cm, 'cm')].filter(Boolean).join(' · ');
    const picture = row.photo_available
      ? `<img src="/api/progress/photo?name=${encodeURIComponent(row.photo)}" alt="${esc(fmtD(row.date))} fotoğrafı" loading="lazy">`
      : `<div class="progress-missing">Fotoğraf dosyası bulunamadı</div>`;
    return `<figure>${picture}<figcaption><strong>${fmtD(row.date)}</strong>${body ? '<span>' + body + '</span>' : ''}
      ${row.note ? '<span>' + esc(row.note) + '</span>' : ''}</figcaption></figure>`;
  }

  function compare() {
    const rows = [checkins.find(row => row.date === before.value), checkins.find(row => row.date === after.value)];
    const flagged = rows.filter(row => row?.comparable === false);
    const warning = $('#progress-photo-warning');
    warning.hidden = !flagged.length;
    warning.textContent = flagged.length
      ? 'Bu fotoğraf karşılaştırılamaz olarak işaretli (poz, ışık veya mesafe farklı); farkı görsel olarak yorumlama.' : '';
    $('#progress-compare').innerHTML = rows.map(row => row ? figure(row) : '').join('');
  }

  function photos(list) {
    const withPhoto = list.filter(row => row.photo);
    $('#progress-photos-block').hidden = !withPhoto.length;
    if (!withPhoto.length) return;
    const options = withPhoto.map(row => `<option value="${esc(row.date)}">${esc(fmtD(row.date))}${
      row.comparable === false ? ' (karşılaştırılamaz)' : ''}</option>`).join('');
    before.innerHTML = after.innerHTML = options;
    const usable = withPhoto.filter(row => row.comparable !== false);
    const pair = usable.length > 1 ? usable : withPhoto;
    before.value = pair[0].date;
    after.value = pair.at(-1).date;
    compare();
  }

  async function load() {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = content.hidden = true;
    status.hidden = false;
    status.textContent = 'Gym ilerleme kayıtları yükleniyor…';
    try {
      const data = await api('/api/progress', { signal: current.signal });
      if (current.signal.aborted) return;
      checkins = data.checkins;
      if (!checkins.length && !data.lifts.length && !data.estimates.length) {
        status.textContent = 'Henüz gym ilerleme kaydı yok.';
        return;
      }
      estimates(data.estimates);
      lifts(data.lifts);
      tape(checkins);
      photos(checkins);
      content.hidden = false;
      status.hidden = true;
    } catch (error) {
      if (current.signal.aborted) return;
      status.textContent = 'Gym ilerleme kayıtları yüklenemedi.';
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', load);
  before.addEventListener('change', compare);
  after.addEventListener('change', compare);
  return load;
})();
