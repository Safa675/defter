'use strict';

const loadConnections = (() => {
  const kpisEl = $('#conn-kpis');
  const groupsEl = $('#conn-groups');
  const systemEl = $('#conn-system');
  const dbMetaEl = $('#conn-db-meta');
  const statusEl = $('#conn-status');
  const refreshBtn = $('#conn-refresh');
  const badgeEl = $('#conn-badge');

  const numFmt = new Intl.NumberFormat('tr-TR');
  const pctFmt = new Intl.NumberFormat('tr-TR', { maximumFractionDigits: 1 });
  const timeFmt = new Intl.DateTimeFormat('tr-TR', {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  });

  const STATUS_TEXT = {
    connected: 'Bağlı',
    partial: 'Kısmi',
    pending: 'Bekliyor',
    disconnected: 'Bağlı değil',
  };

  const TAB_CTA = {
    mail: 'E-postayı aç',
    records: 'Kayıtlarda ara',
    notes: 'Notları aç',
    fitness: 'Fitness’ı aç',
    tl: 'Zaman çizgisi',
    mx: 'Eşleşmeler',
  };

  let request = null;
  let hasData = false;

  function fmtBytes(bytes) {
    if (bytes == null) return '';
    if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + ' GB';
    if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + ' MB';
    return Math.round(bytes / 1024) + ' KB';
  }

  function fmtStamp(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : timeFmt.format(d);
  }

  function fmtRange(first, last) {
    if (!first && !last) return '';
    if (first === last) return fmtD(first);
    return `${fmtD(first)} – ${fmtD(last)}`;
  }

  function renderKpis(s) {
    const pct = s.total_sources ? Math.round((s.connected / s.total_sources) * 100) : 0;
    const emb = s.embeddings || { embedded: 0, passages: 0, model: null, pct: 0 };
    const span = fmtRange(s.first, s.last) || 'Henüz kayıt yok';
    const matchMeta = s.pending_matches
      ? `<button type="button" class="link" data-open-tab="mx">${numFmt.format(s.pending_matches)} bekleyen eşleşme</button>`
      : 'Bekleyen eşleşme yok';

    kpisEl.innerHTML = `
      <div class="conn-kpi">
        <span class="conn-kpi-label">Bağlı kaynak</span>
        <strong class="conn-kpi-val">${s.connected} <small>/ ${s.total_sources}</small></strong>
        <div class="conn-bar"><i data-w="${pct}"></i></div>
      </div>
      <div class="conn-kpi">
        <span class="conn-kpi-label">Toplam kayıt</span>
        <strong class="conn-kpi-val">${numFmt.format(s.total_records)}</strong>
        <span class="conn-kpi-sub">${esc(span)}</span>
      </div>
      <div class="conn-kpi">
        <span class="conn-kpi-label">Kişiler</span>
        <strong class="conn-kpi-val">${numFmt.format(s.people)}</strong>
        <span class="conn-kpi-sub">${matchMeta}</span>
      </div>
      <div class="conn-kpi">
        <span class="conn-kpi-label">Anlamsal indeks</span>
        <strong class="conn-kpi-val">%${pctFmt.format(emb.pct || 0)}</strong>
        <span class="conn-kpi-sub">${emb.passages ? `${numFmt.format(emb.embedded)} / ${numFmt.format(emb.passages)} · ${esc(emb.model || 'vektör')}` : 'Vektör yok'}</span>
      </div>`;

    for (const bar of kpisEl.querySelectorAll('.conn-bar i')) {
      bar.style.width = bar.dataset.w + '%';
    }
  }

  function renderCard(card) {
    const it = { ...card, ...card.i18n?.[I18N.getLang()] };
    const st = it.status || 'disconnected';
    const range = fmtRange(it.first, it.last);
    const updated = fmtStamp(it.updated_at);
    const metaBits = [range, updated ? `Son: ${updated}` : ''].filter(Boolean);

    const subHtml = (it.subitems && it.subitems.length)
      ? `<ul class="conn-sublist">${it.subitems.map(sub => `
          <li>
            <div class="conn-sub-main">
              <span class="conn-dot st-${esc(sub.status || 'connected')}" aria-hidden="true"></span>
              <span class="conn-sub-label">${esc(sub.label)}</span>
              <span class="conn-sub-val">${esc(sub.value)}</span>
            </div>
            ${sub.meta ? `<div class="conn-sub-meta">${esc(sub.meta)}</div>` : ''}
          </li>`).join('')}</ul>`
      : '';

    const ctaHtml = it.tab
      ? `<button type="button" class="conn-open" data-open-tab="${esc(it.tab)}" ${it.filter ? `data-open-filter="${esc(it.filter)}"` : ''}>${esc(TAB_CTA[it.tab] || 'Aç')} →</button>`
      : '';

    const setupOpen = st === 'disconnected' || st === 'pending';
    const setupHtml = it.setup
      ? `<details class="conn-setup"${setupOpen ? ' open' : ''}><summary>Nasıl bağlanır?</summary><p>${esc(it.setup)}</p></details>`
      : '';

    return `<article class="conn-card st-${esc(st)}">
      <div class="conn-card-top">
        <div class="conn-card-title">
          <h3>${esc(it.name)}</h3>
          <span class="conn-pill st-${esc(st)}">${esc(STATUS_TEXT[st] || st)}</span>
        </div>
        <div class="conn-card-metric">
          <strong>${numFmt.format(it.count)}</strong>
          <span>${esc(it.unit)}</span>
        </div>
      </div>
      <p class="conn-card-detail">${esc(it.detail)}</p>
      ${metaBits.length ? `<div class="conn-card-meta">${esc(metaBits.join(' · '))}</div>` : ''}
      ${subHtml}
      ${(ctaHtml || setupHtml) ? `<div class="conn-card-foot">${ctaHtml}${setupHtml}</div>` : ''}
    </article>`;
  }

  function render(data) {
    const s = data.summary || {};
    if (badgeEl) {
      badgeEl.textContent = `${s.connected}/${s.total_sources}`;
      badgeEl.hidden = !s.total_sources;
    }

    const dbBits = [
      s.db_bytes != null ? fmtBytes(s.db_bytes) : '',
      s.db_updated ? `Güncelleme: ${fmtStamp(s.db_updated)}` : '',
    ].filter(Boolean);
    dbMetaEl.textContent = dbBits.join(' · ');

    renderKpis(s);

    groupsEl.innerHTML = (data.groups || []).map(g => `
      <section class="conn-group">
        <h2>${esc(g.title)}</h2>
        <div class="conn-grid">${(g.items || []).map(renderCard).join('')}</div>
      </section>`).join('');

    const idInfo = s.identity || { configured: false, entries: 0 };
    const sysBits = [
      `<span><strong>Kimlik (me.txt):</strong> ${idInfo.configured ? `Yapılandırıldı (${idInfo.entries} girdi)` : 'Ayarlanmamış'}</span>`,
      s.db_bytes != null ? `<span><strong>Yerel veritabanı:</strong> ${esc(fmtBytes(s.db_bytes))}</span>` : '',
      s.db_updated ? `<span><strong>Son yazma:</strong> ${esc(fmtStamp(s.db_updated))}</span>` : '',
    ].filter(Boolean);
    systemEl.innerHTML = sysBits.join('');
    systemEl.hidden = !sysBits.length;
  }

  function handleNavClick(e) {
    const btn = e.target.closest('[data-open-tab]');
    if (!btn) return;
    const tab = btn.dataset.openTab;
    const filter = btn.dataset.openFilter;
    setTab(tab);
    if ((tab === 'records' || tab === 'notes') && filter) {
      const prefix = tab === 'notes' ? 'notes' : 'record';
      const form = $(`#${prefix}-form`);
      const sources = form.elements.source;
      sources.value = filter;
      if (!$(`#${prefix}-detail`).hidden) $(`#${prefix}-close`).click();
      if (tab === 'notes') form.elements.view.value = 'active';
      if (tab === 'notes' || form.elements.q.value.trim()) form.requestSubmit();
      form.elements.q.focus();
    }
  }

  kpisEl.addEventListener('click', handleNavClick);
  groupsEl.addEventListener('click', handleNavClick);
  refreshBtn.addEventListener('click', () => load(true));

  async function load(manual = false) {
    request?.abort();
    const ctrl = new AbortController();
    request = ctrl;
    if (manual || !hasData) {
      statusEl.hidden = false;
      statusEl.textContent = manual ? 'Bağlantılar yenileniyor…' : 'Bağlantılar yükleniyor…';
    }
    if (manual) refreshBtn.disabled = true;
    try {
      const data = await api('/api/connections', { signal: ctrl.signal });
      if (ctrl.signal.aborted) return;
      hasData = true;
      statusEl.hidden = true;
      render(data);
    } catch (err) {
      if (err.name === 'AbortError' || (!manual && hasData)) return;
      statusEl.hidden = false;
      statusEl.textContent = 'Bağlantılar yüklenemedi.';
    } finally {
      if (request === ctrl) refreshBtn.disabled = false;
    }
  }

  window.addEventListener('defter:lang', () => { if (!$('#connections').hidden) load(); });

  return load;
})();
