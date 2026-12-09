'use strict';

(() => {
  const form = $('#record-form');
  const status = $('#record-status');
  const results = $('#record-results');
  const more = $('#record-more');
  const detail = $('#record-detail');
  const body = $('#record-body');
  const close = $('#record-close');
  const columns = $('.record-columns');
  const KIND = {
    whatsapp: ['WhatsApp', 'wa'],
    brain_conversation: ['AI sohbeti', 'ai'],
    brain_session: ['AI sohbeti', 'ai'],
    brain_note: ['Not', 'note'],
    note: ['Not', 'note'],
  };
  let searchParams;
  let nextPage;
  let searchRequest;
  let detailRequest;
  let selected;

  function marked(parts) {
    const [before, hit, after] = parts;
    return esc(before) + (hit ? '<mark>' + esc(hit) + '</mark>' : '') + esc(after);
  }

  function label(record) {
    const [name, color] = KIND[record.kind];
    return `<span class="record-kind record-${color}">${name}</span>`;
  }

  function dateLabel(record) {
    return [fmtD(record.day), record.time].filter(Boolean).join(' · ');
  }

  function hideDetail(restoreFocus = false) {
    detailRequest?.abort();
    detail.hidden = true;
    columns.classList.remove('with-detail');
    if (selected) {
      selected.removeAttribute('aria-current');
      if (restoreFocus) selected.focus({ preventScroll: true });
    }
    selected = null;
  }

  function addResult(record) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'record-result';
    button.innerHTML = `<span class="record-meta">${label(record)}<span>${esc(dateLabel(record))}</span></span>
      <strong>${esc(record.title || 'Başlıksız kayıt')}</strong>
      ${record.sender ? `<span class="muted">${esc(record.sender)}</span>` : ''}
      <span class="record-excerpt">${marked(record.preview)}</span>`;
    button.addEventListener('click', () => {
      selected?.removeAttribute('aria-current');
      selected = button;
      selected.setAttribute('aria-current', 'true');
      openRecord(record);
    });
    results.append(button);
  }

  async function loadResults(page) {
    searchRequest?.abort();
    const request = searchRequest = new AbortController();
    const params = new URLSearchParams(searchParams);
    params.set('page', page);
    more.disabled = true;
    status.textContent = 'Aranıyor…';
    try {
      const response = await api('/api/records?' + params, { signal: request.signal });
      if (request.signal.aborted) return;
      response.results.forEach(addResult);
      nextPage = response.next;
      const count = results.childElementCount;
      status.textContent = count ? `${count} kayıt gösteriliyor` : 'Eşleşen kayıt bulunamadı.';
      more.hidden = nextPage === null;
    } catch (error) {
      if (!request.signal.aborted) status.textContent = 'Arama tamamlanamadı. Tekrar deneyin.';
    } finally {
      if (!request.signal.aborted) more.disabled = false;
    }
  }

  async function openRecord(record, offset = null) {
    detailRequest?.abort();
    const request = detailRequest = new AbortController();
    const params = new URLSearchParams({ key: record.key, q: searchParams.get('q') });
    if (offset !== null) params.set('offset', offset);
    detail.hidden = false;
    columns.classList.add('with-detail');
    body.textContent = 'Kaynak yükleniyor…';
    close.focus({ preventScroll: true });
    detail.scrollTop = 0;
    try {
      const item = await api(`/api/records/${record.id}?${params}`, { signal: request.signal });
      if (request.signal.aborted) return;
      body.innerHTML = `<div class="record-meta">${label(item)}<span>${esc(dateLabel(item))}</span></div>
        <h2>${esc(item.title || 'Başlıksız kayıt')}</h2>
        ${item.sender ? `<p class="muted">${esc(item.sender)}</p>` : ''}
        ${item.source ? `<p class="record-source"><span>Kaynak</span><code>${esc(item.source)}</code></p>` : ''}
        ${item.reference ? `<p class="record-source"><span>Defter referansı</span><code>${esc(item.reference)}</code></p>` : ''}
        <div class="record-text">${marked(item.body)}</div>
        ${item.prev !== null || item.next !== null ? `<div class="record-pages">
          <button type="button" id="record-prev" ${item.prev === null ? 'disabled' : ''}>Önceki bölüm</button>
          <button type="button" id="record-next" ${item.next === null ? 'disabled' : ''}>Sonraki bölüm</button>
          <small>${item.offset + 1}–${item.end} / ${item.total} karakter</small>
        </div>` : ''}`;
      $('#record-prev')?.addEventListener('click', () => openRecord(record, item.prev));
      $('#record-next')?.addEventListener('click', () => openRecord(record, item.next));
      const match = $('mark', body);
      if (match) detail.scrollTop = Math.max(0, match.getBoundingClientRect().top - detail.getBoundingClientRect().top - 150);
    } catch (error) {
      if (!request.signal.aborted) body.textContent = 'Kaynak açılamadı. Kayıt değişmiş olabilir. Aramayı yenileyin.';
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    searchRequest?.abort();
    hideDetail();
    searchParams = new URLSearchParams(new FormData(form));
    results.replaceChildren();
    nextPage = null;
    more.hidden = true;
    if (!searchParams.get('q').trim()) {
      status.textContent = 'Bir arama terimi yazın.';
      return;
    }
    if (searchParams.get('from') && searchParams.get('to') &&
        searchParams.get('from') > searchParams.get('to')) {
      status.textContent = 'Başlangıç tarihi bitiş tarihinden sonra olamaz.';
      return;
    }
    loadResults(0);
  });
  more.addEventListener('click', () => { if (nextPage !== null) loadResults(nextPage); });
  close.addEventListener('click', () => hideDetail(true));
  detail.addEventListener('keydown', event => {
    if (event.key === 'Escape') hideDetail(true);
  });
})();
