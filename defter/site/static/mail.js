'use strict';

const loadMail = (() => {
  const form = $('#mail-form');
  const summaryEl = $('#mail-summary');
  const accountsEl = $('#mail-accounts');
  const setupBox = $('#mail-setup');
  const setupSummary = $('#mail-setup-summary');
  const setupBody = $('#mail-setup-body');
  const statusEl = $('#mail-status');
  const resultsEl = $('#mail-results');
  const moreBtn = $('#mail-more');
  const resetBtn = $('#mail-reset');
  const detailEl = $('#mail-detail');
  const bodyEl = $('#mail-body');
  const closeBtn = $('#mail-close');
  const columnsEl = $('.mail-columns');
  const numFmt = new Intl.NumberFormat('tr-TR');
  const timeFmt = new Intl.DateTimeFormat('tr-TR', {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  });
  const PROVIDER = {
    gmail: 'Gmail / Workspace',
    'proton-bridge': 'Proton Bridge',
    export: 'Dışa aktarım',
    imap: 'IMAP',
  };

  let activeAccount = 'all';
  let nextPage = null;
  let listRequest = null;
  let detailRequest = null;
  let selectedBtn = null;
  let lastAccounts = [];

  function marked(parts) {
    const [before, hit, after] = parts || ['', '', ''];
    return esc(before) + (hit ? '<mark>' + esc(hit) + '</mark>' : '') + esc(after);
  }

  function dateLabel(item) {
    return [fmtD(item.day), item.time].filter(Boolean).join(' · ');
  }

  function syncStamp(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : 'Son: ' + timeFmt.format(d);
  }

  function accountTone(account) {
    const a = String(account || '').toLowerCase();
    if (a.includes('proton')) return 'tone-proton';
    if (a.includes('gmail') || a.includes('personal')) return 'tone-personal';
    return 'tone-work';
  }

  function hasFilters() {
    const fd = new FormData(form);
    return Boolean(
      activeAccount !== 'all' ||
      (fd.get('q') || '').trim() ||
      (fd.get('direction') || 'all') !== 'all' ||
      fd.get('from') ||
      fd.get('to')
    );
  }

  function hideDetail(restoreFocus = false) {
    detailRequest?.abort();
    detailEl.hidden = true;
    columnsEl.classList.remove('with-detail');
    if (selectedBtn) {
      selectedBtn.removeAttribute('aria-current');
      if (restoreFocus) selectedBtn.focus({ preventScroll: true });
    }
    selectedBtn = null;
  }

  function renderAccounts(accounts, summary) {
    lastAccounts = accounts;
    summaryEl.textContent = `${numFmt.format(summary.total)} e-posta · ${summary.accounts_connected} / ${summary.accounts_total} hesap bağlı`;
    const allCard = `<button type="button" class="mail-acct${activeAccount === 'all' ? ' on' : ''}" data-account="all" aria-pressed="${activeAccount === 'all'}">
      <span class="mail-acct-top"><strong>Tüm hesaplar</strong><span class="mail-pill ok">${summary.accounts_connected} bağlı</span></span>
      <span class="mail-acct-count">${numFmt.format(summary.total)} e-posta</span>
      <span class="mail-acct-meta">${numFmt.format(summary.in_count)} gelen · ${numFmt.format(summary.out_count)} giden</span>
    </button>`;
    const cards = accounts.map(acct => {
      const on = activeAccount === acct.account;
      const connected = acct.status === 'connected';
      const pill = connected ? '<span class="mail-pill ok">Bağlı</span>' : '<span class="mail-pill pending">Kurulum bekliyor</span>';
      const meta = connected
        ? `${numFmt.format(acct.in_count)} gelen · ${numFmt.format(acct.out_count)} giden${acct.last_fetch ? ' · ' + syncStamp(acct.last_fetch) : ''}`
        : `${PROVIDER[acct.provider] || acct.provider} · Henüz eşitlenmedi`;
      return `<button type="button" class="mail-acct ${accountTone(acct.account)}${on ? ' on' : ''}" data-account="${esc(acct.account)}" aria-pressed="${on}">
        <span class="mail-acct-top"><strong>${esc(acct.account)}</strong>${pill}</span>
        <span class="mail-acct-count">${numFmt.format(acct.total)} e-posta <small>${esc(PROVIDER[acct.provider] || acct.provider)}</small></span>
        <span class="mail-acct-meta">${esc(meta)}</span>
      </button>`;
    }).join('');
    accountsEl.innerHTML = allCard + cards;

    const pending = accounts.filter(a => a.status !== 'connected');
    if (pending.length) {
      setupBox.hidden = false;
      setupSummary.textContent = `${pending.map(a => a.account).join(', ')} için kurulum bekleniyor — bağlama seçenekleri`;
      setupBody.innerHTML = pending.map(a => {
        if (a.provider === 'export') {
          return `<div class="mail-setup-item">
            <p><strong>${esc(a.account)}</strong> — ücretsiz Proton Mail dışa aktarımı:</p>
            <ul>
              <li>Terminalde <code>proton-export-defter</code> komutunu çalıştırıp Proton girişi + 2FA doğrulaması yapın (dosyalar <code>data/private/life/mail/${esc(a.account)}/</code> içine kaydedilir).</li>
              <li>Yedek bitince saatlik <code>defter-life</code> görevi (veya <code>defter refresh</code>) <code>.eml</code> dosyalarını otomatik içe aktarır.</li>
            </ul>
          </div>`;
        }
        if (a.provider === 'proton-bridge' || a.account.includes('proton')) {
          return `<div class="mail-setup-item">
            <p><strong>${esc(a.account)}</strong> (uçtan uca şifreli olduğu için genel IMAP açmaz; iki resmi yol var):</p>
            <ul>
              <li><strong>Ücretli Proton planı (saatlik canlı eşitleme):</strong> Linux'ta <code>protonmail-bridge</code> kurup giriş yapın (<code>127.0.0.1:1143</code>), ardından Bridge şifresini anahtarlığa kaydedin:<br>
                <code>secret-tool store --label "brain mail proton" service brain-mail account ${esc(a.label)}</code></li>
              <li><strong>Ücretsiz Proton planı (yerel dışa aktarım):</strong> Resmi <code>proton-mail-export-cli</code> aracıyla <code>data/private/life/mail/${esc(a.account)}/</code> klasörüne yedek alın; saatlik yenileme <code>.eml</code> dosyalarını otomatik içe aktarır.</li>
            </ul>
          </div>`;
        }
        return `<div class="mail-setup-item">
          <p><strong>${esc(a.account)}</strong> için anahtarlık kaydı gerekli: <code>secret-tool store --label "brain mail ${esc(a.label)}" service brain-mail account ${esc(a.label)}</code></p>
        </div>`;
      }).join('');
    } else {
      setupBox.hidden = true;
    }
  }

  function addMessageRow(item) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'record-result mail-item';
    const dirLabel = item.direction === 'out' ? 'Giden' : 'Gelen';
    const counterpart = item.direction === 'out'
      ? (item.to ? 'Kime: ' + item.to : '')
      : (item.from ? 'Kimden: ' + item.from : '');
    const tags = (item.labels || [])
      .filter(l => !['INBOX', 'SENT', 'UNREAD', 'CATEGORY_PERSONAL'].includes(l))
      .slice(0, 3)
      .map(l => `<span class="mail-tag">${esc(l)}</span>`).join('');
    btn.innerHTML = `<span class="record-meta">
        <span class="mail-acct-badge ${accountTone(item.account)}">${esc(item.account)}</span>
        <span class="mail-dir mail-dir-${item.direction}">${dirLabel}</span>
        <span>${esc(dateLabel(item))}</span>
        ${tags}
      </span>
      <strong>${esc(item.subject || '(Konusuz)')}</strong>
      ${counterpart ? `<span class="muted mail-who">${esc(counterpart)}</span>` : ''}
      <span class="record-excerpt">${marked(item.preview)}</span>`;
    btn.addEventListener('click', () => {
      selectedBtn?.removeAttribute('aria-current');
      selectedBtn = btn;
      selectedBtn.setAttribute('aria-current', 'true');
      openMail(item);
    });
    resultsEl.append(btn);
  }

  function currentQueryParams(page) {
    const fd = new FormData(form);
    const params = new URLSearchParams();
    if (activeAccount !== 'all') params.set('account', activeAccount);
    const q = (fd.get('q') || '').trim();
    if (q) params.set('q', q);
    const dir = fd.get('direction') || 'all';
    if (dir !== 'all') params.set('direction', dir);
    if (fd.get('from')) params.set('from', fd.get('from'));
    if (fd.get('to')) params.set('to', fd.get('to'));
    params.set('page', page);
    return params;
  }

  let loadedPage = 0;

  async function fetchList(page, replace, { silent = false } = {}) {
    if (silent && (!detailEl.hidden || loadedPage > 0 || form.contains(document.activeElement))) return;
    listRequest?.abort();
    const req = listRequest = new AbortController();
    const params = currentQueryParams(page);
    if (replace && !silent) {
      hideDetail();
      resultsEl.replaceChildren();
      nextPage = null;
      moreBtn.hidden = true;
    }
    if (!silent) {
      moreBtn.disabled = true;
      resetBtn.hidden = !hasFilters();
      statusEl.textContent = 'E-postalar yükleniyor…';
    }
    try {
      const data = await api('/api/mail?' + params, { signal: req.signal });
      if (req.signal.aborted) return;
      if (replace && silent) {
        resultsEl.replaceChildren();
        selectedBtn = null;
      }
      loadedPage = page;
      resetBtn.hidden = !hasFilters();
      renderAccounts(data.accounts, data.summary);
      data.messages.forEach(addMessageRow);
      nextPage = data.next;
      const shown = resultsEl.childElementCount;
      if (shown) {
        statusEl.textContent = `${numFmt.format(data.total_matching)} e-postadan ${numFmt.format(shown)} tanesi gösteriliyor`;
      } else {
        const acctObj = lastAccounts.find(a => a.account === activeAccount);
        statusEl.textContent = acctObj && acctObj.status !== 'connected'
          ? `${acctObj.account} henüz eşitlenmedi. Yukarıdaki kurulum adımlarından bağlayabilirsiniz.`
          : 'Bu filtrelere uyan e-posta bulunamadı.';
      }
      moreBtn.hidden = nextPage === null;
    } catch (error) {
      if (!req.signal.aborted && !silent) statusEl.textContent = 'E-postalar yüklenemedi. Tekrar deneyin.';
    } finally {
      if (!req.signal.aborted) moreBtn.disabled = false;
    }
  }

  async function openMail(item) {
    detailRequest?.abort();
    const req = detailRequest = new AbortController();
    const fd = new FormData(form);
    const params = new URLSearchParams({ key: item.key });
    const q = (fd.get('q') || '').trim();
    if (q) params.set('q', q);
    detailEl.hidden = false;
    columnsEl.classList.add('with-detail');
    bodyEl.textContent = 'E-posta yükleniyor…';
    closeBtn.focus({ preventScroll: true });
    detailEl.scrollTop = 0;
    try {
      const full = await api(`/api/mail/${item.id}?${params}`, { signal: req.signal });
      if (req.signal.aborted) return;
      const dirLabel = full.direction === 'out' ? 'Giden' : 'Gelen';
      const labelsHtml = (full.labels || []).length
        ? `<div class="mail-kv"><span>Etiketler</span><div class="mail-tags">${full.labels.map(l => `<span class="mail-tag">${esc(l)}</span>`).join('')}</div></div>`
        : '';
      const threadHtml = (full.thread_messages || []).length > 1
        ? `<section class="mail-thread">
            <h3>Aynı konu dizisi (${full.thread_messages.length})</h3>
            ${full.thread_messages.map(m => {
              const cur = m.id === full.id;
              return `<button type="button" class="mail-thread-item${cur ? ' current' : ''}" data-mid="${m.id}" data-mkey="${esc(m.key)}">
                <span class="record-meta">
                  <span class="mail-dir mail-dir-${m.direction}">${m.direction === 'out' ? 'Giden' : 'Gelen'}</span>
                  <span>${esc(dateLabel(m))}</span>
                </span>
                <strong>${esc(m.from || m.to || '')}</strong>
                <span class="muted">${esc(m.snippet || '(Özet yok)')}</span>
              </button>`;
            }).join('')}
          </section>`
        : '';
      bodyEl.innerHTML = `<div class="record-meta">
          <span class="mail-acct-badge ${accountTone(full.account)}">${esc(full.account)}</span>
          <span class="mail-dir mail-dir-${full.direction}">${dirLabel}</span>
          <span>${esc(dateLabel(full))}</span>
        </div>
        <h2>${esc(full.subject || '(Konusuz)')}</h2>
        <div class="mail-headers">
          ${full.from ? `<div class="mail-kv"><span>Kimden</span><div>${esc(full.from)}</div></div>` : ''}
          ${full.to ? `<div class="mail-kv"><span>Kime</span><div>${esc(full.to)}</div></div>` : ''}
          <div class="mail-kv"><span>Hesap</span><div>${esc(full.account)}</div></div>
          ${labelsHtml}
        </div>
        <div class="record-text mail-snippet">${marked(full.snippet_parts) || '<span class="muted">Özet metni yok.</span>'}</div>
        <p class="mail-privacy-note">Gizlilik sınırı: Defter e-postalarda yalnızca üstbilgileri ve ilk 200 karakterlik özeti saklar; tam gövde ve ekler indirilmez.</p>
        ${threadHtml}`;
      for (const tb of bodyEl.querySelectorAll('.mail-thread-item')) {
        tb.addEventListener('click', () => {
          const mid = Number(tb.dataset.mid);
          if (mid && mid !== full.id) openMail({ id: mid, key: tb.dataset.mkey });
        });
      }
    } catch (error) {
      if (!req.signal.aborted) bodyEl.textContent = 'E-posta ayrıntısı açılamadı. Listeyi yenileyin.';
    }
  }

  accountsEl.addEventListener('click', event => {
    const btn = event.target.closest('button[data-account]');
    if (!btn) return;
    activeAccount = btn.dataset.account;
    fetchList(0, true);
  });

  form.addEventListener('submit', event => {
    event.preventDefault();
    const fd = new FormData(form);
    if (fd.get('from') && fd.get('to') && fd.get('from') > fd.get('to')) {
      statusEl.textContent = 'Başlangıç tarihi bitiş tarihinden sonra olamaz.';
      return;
    }
    fetchList(0, true);
  });

  form.elements.direction.addEventListener('change', () => fetchList(0, true));
  resetBtn.addEventListener('click', () => {
    form.reset();
    activeAccount = 'all';
    fetchList(0, true);
  });
  moreBtn.addEventListener('click', () => { if (nextPage !== null) fetchList(nextPage, false); });
  closeBtn.addEventListener('click', () => hideDetail(true));
  detailEl.addEventListener('keydown', event => { if (event.key === 'Escape') hideDetail(true); });

  return ({ silent = false } = {}) => fetchList(0, true, { silent });
})();
