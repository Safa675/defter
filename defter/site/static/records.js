'use strict';

function setupRecordView(tab, prefix) {
  const browsingNotes = tab === 'notes';
  const hash = '#' + tab;
  const get = name => $(`#${prefix}-${name}`);
  const form = get('form');
  const status = get('status');
  const results = get('results');
  const more = get('more');
  const detail = get('detail');
  const body = get('body');
  const close = get('close');
  const columns = $('.record-columns', $(hash));
  const list = $('.record-list', columns);
  const dates = $('.record-dates', form);
  const dateCount = $('#record-date-count');
  const KIND = {
    whatsapp: ['WhatsApp', 'wa'],
    brain_conversation: ['AI sohbeti', 'ai'],
    brain_session: ['AI sohbeti', 'ai'],
    brain_note: ['Second Brain', 'note'],
    note: ['Second Brain', 'note'],
    keep_note: ['Google Keep', 'keep'],
    email: ['E-posta', 'email'],
  };
  const NOTE_LABELS = {
    origin: { distilled: 'Damıtılan', agent: 'Ajan', manual: 'Elle' },
    kind: { decision: 'Karar', fact: 'Bilgi', preference: 'Tercih', event: 'Olay', lesson: 'Ders', todo: 'Yapılacak' },
  };
  const LOG_FILTERS = ['origin', 'kind', 'topic', 'conversation'];
  const logFilters = browsingNotes ? $('.notes-log-filters', form) : null;
  const conversationChip = browsingNotes ? $('.notes-conversation-filter', form) : null;
  const count = n => Number(n).toLocaleString('tr-TR');
  let searchParams;
  let total = null;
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
    if (record.kind === 'keep_note' && !record.has_edit_date) return `İçe aktarıldı · ${fmtD(record.day)}`;
    return [fmtD(record.day), record.time].filter(Boolean).join(' · ');
  }

  function noteTags(record, { origin = true } = {}) {
    if (record.kind !== 'brain_note') return '';
    const tag = (text, extra = '') => `<span class="note-tag${extra}">${esc(text)}</span>`;
    return [
      record.topic && tag(record.topic, ' note-topic'),
      record.note_kind && tag(NOTE_LABELS.kind[record.note_kind] || record.note_kind),
      origin && record.note_origin && tag(NOTE_LABELS.origin[record.note_origin] || record.note_origin,
        ` note-origin-${esc(record.note_origin)}`),
    ].filter(Boolean).join('');
  }

  function recordMeta(record) {
    return `<span class="record-meta">${label(record)}<time datetime="${esc(record.day)}">${esc(dateLabel(record))}</time>
      ${record.pinned ? '<span>Sabit</span>' : ''}${record.archived ? '<span>Arşiv</span>' : ''}${noteTags(record)}</span>`;
  }

  // A distilled note links to the conversation it came from; a conversation lists the notes distilled from it.
  function sourceConversation(item) {
    const source = item.source_conversation;
    if (!source) return '';
    if (!source.record) {
      return `<p class="record-linked-source record-byline">Kaynak sohbet dizinde yok: <code>${esc(source.path)}</code></p>`;
    }
    const { id, key, title } = source.record;
    return `<p class="record-linked-source"><a href="#records/${esc(id)}/${esc(key)}">Kaynak sohbete git</a>
      <span>${esc(title || 'Başlıksız sohbet')}</span></p>`;
  }

  function distilledNotes(item) {
    const linked = item.distilled_notes;
    if (!linked?.total) return '';
    return `<section class="record-linked" aria-label="Bu sohbetten çıkarılan notlar">
      <h3>Bu sohbetten çıkarılan notlar (${count(linked.total)})</h3>
      <ul>${linked.items.map(note => `<li><a href="#notes/${esc(note.id)}/${esc(note.key)}">${esc(note.title || 'Başlıksız not')}</a>
        <span class="record-meta"><time datetime="${esc(note.day)}">${esc(fmtD(note.day))}</time>${noteTags(note, { origin: false })}</span></li>`).join('')}</ul>
      ${linked.total > linked.items.length ? `<button type="button" data-linked-all>Tümünü gör (${count(linked.total)})</button>` : ''}
    </section>`;
  }

  function setConversation(path, title = '') {
    if (!conversationChip) return;
    form.elements.conversation.value = path;
    conversationChip.hidden = !path;
    conversationChip.setAttribute('aria-label', `Sohbet filtresini kaldır: ${title || path}`);
    conversationChip.innerHTML = path ? `<span>Sohbet: ${esc(title || path)}</span><span aria-hidden="true">×</span>` : '';
  }

  // The origin, kind, topic and conversation filters belong to the log view only; disabled fields stay out of the query.
  function syncLogFilters() {
    if (!logFilters) return;
    const log = form.elements.view.value === 'log';
    logFilters.hidden = !log;
    for (const name of LOG_FILTERS) form.elements[name].disabled = !log;
    for (const name of ['origin', 'kind', 'topic']) form.elements[name].classList.toggle('on', form.elements[name].value !== 'all');
    if (!log) setConversation('');
  }

  function showFacets(facets) {
    const counts = name => new Map((facets[name] || []).map(facet => [facet.value, facet.count]));
    for (const name of ['origin', 'kind']) {
      const found = counts(name);
      for (const option of form.elements[name].options) {
        if (option.value !== 'all') option.textContent = `${NOTE_LABELS[name][option.value]} (${count(found.get(option.value) || 0)})`;
      }
    }
    const topic = form.elements.topic;
    const current = topic.value;
    const topics = counts('topic');
    if (current !== 'all' && !topics.has(current)) topics.set(current, 0);
    topic.replaceChildren(new Option('Tüm konular', 'all'),
      ...[...topics].map(([value, n]) => new Option(`${value} (${count(n)})`, value)));
    topic.value = current;
  }

  function hideDetail(restoreFocus = false) {
    detailRequest?.abort();
    detail.hidden = true;
    columns.classList.remove('with-detail');
    if (location.hash.match(RECORD_HASH)?.[1] === tab) history.replaceState(null, '', hash);
    if (selected) {
      selected.removeAttribute('aria-current');
      if (restoreFocus) selected.focus({ preventScroll: true });
    } else if (restoreFocus) form.elements.q.focus({ preventScroll: true });
    selected = null;
  }

  function addResult(record) {
    const link = document.createElement('a');
    link.href = `${hash}/${record.id}/${record.key}`;
    link.className = 'record-result';
    link.innerHTML = `${recordMeta(record)}
      <strong>${esc(record.title || 'Başlıksız kayıt')}</strong>
      ${record.sender ? `<span class="record-sender">${esc(record.sender)}</span>` : ''}
      ${record.preview.some(Boolean) ? `<span class="record-excerpt">${marked(record.preview)}</span>` : ''}`;
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      selected?.removeAttribute('aria-current');
      selected = link;
      selected.setAttribute('aria-current', 'true');
      history.replaceState(null, '', link.hash);
      openRecord(record, searchParams.get('q'));
    });
    results.append(link);
  }

  async function loadResults(page) {
    searchRequest?.abort();
    const request = searchRequest = new AbortController();
    const params = new URLSearchParams(searchParams);
    params.set('page', page);
    more.disabled = true;
    status.textContent = 'Aranıyor…';
    try {
      const response = await api(`/api/${tab}?` + params, { signal: request.signal });
      if (request.signal.aborted) return;
      response.results.forEach(addResult);
      if (page === 0 && response.facets) showFacets(response.facets);
      if (page === 0 && 'conversation' in response) {
        setConversation(params.get('conversation') || '', response.conversation?.title);
      }
      if (page === 0) total = response.total ?? null;
      nextPage = response.next;
      const shown = results.childElementCount;
      status.textContent = shown ? browsingNotes ? `${total === null ? '' : `${count(shown)} / `}${count(total ?? shown)} not gösteriliyor`
        : `${shown} sonuç · En yeni önce`
        : browsingNotes ? 'Bu görünümde not bulunamadı.' : 'Eşleşen kayıt bulunamadı.';
      more.hidden = nextPage === null;
    } catch (error) {
      if (!request.signal.aborted) status.textContent = 'Arama tamamlanamadı. Tekrar deneyin.';
    } finally {
      if (!request.signal.aborted) more.disabled = false;
    }
  }

  function highlightNote(text, hit) {
    if (!hit) return;
    const walker = document.createTreeWalker(text, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const at = node.data.indexOf(hit);
      if (at === -1) continue;
      const mark = document.createElement('mark');
      const original = node.splitText(at);
      original.splitText(hit.length);
      mark.textContent = original.data;
      original.replaceWith(mark);
      return;
    }
  }

  function mailHeaders(item) {
    const fields = [['Kimden', item.from], ['Kime', item.to], ['Hesap', item.account]];
    return `<dl class="record-envelope">${fields.filter(([, value]) => value).map(([term, value]) =>
      `<div><dt>${term}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`;
  }

  function keepChecklist(items) {
    return `<ul class="keep-checklist">${items.map(item => `<li><label>
      <input type="checkbox" disabled ${item.checked ? 'checked' : ''}><span>${esc(item.text)}</span>
    </label></li>`).join('')}</ul>`;
  }

  async function openRecord(record, query = '', offset = null) {
    detailRequest?.abort();
    const request = detailRequest = new AbortController();
    const params = new URLSearchParams({ key: record.key, q: query });
    if (offset !== null) params.set('offset', offset);
    detail.hidden = false;
    columns.classList.add('with-detail');
    body.textContent = 'Kaynak yükleniyor…';
    close.focus({ preventScroll: true });
    detail.scrollTop = 0;
    try {
      const item = await api(`/api/records/${record.id}?${params}`, { signal: request.signal });
      if (request.signal.aborted) return;
      const isMail = item.kind === 'email';
      const isNote = typeof item.html === 'string';
      const checklist = item.items?.length && item.offset === 0 && item.next === null ? keepChecklist(item.items) : '';
      body.innerHTML = `${recordMeta(item)}
        <h2>${esc(item.title || 'Başlıksız kayıt')}</h2>
        ${sourceConversation(item)}${distilledNotes(item)}
        ${isMail ? mailHeaders(item) : item.sender ? `<p class="record-byline">${esc(item.sender)}</p>` : ''}
        ${item.labels?.length ? `<p class="record-byline">${esc(item.labels.join(' · '))}</p>` : ''}
        ${isMail ? '<p class="record-extract-label">E-posta alıntısı</p>' : ''}
        <div class="record-text${isNote ? ' record-markdown' : ''}">${checklist || (isNote ? item.html : item.body.some(Boolean) ?
          marked(item.body) : '<span class="record-byline">Bu kayıtta metin yok.</span>')}</div>
        ${item.prev !== null || item.next !== null ? `<div class="record-pages">
          <button type="button" data-record-prev ${item.prev === null ? 'disabled' : ''}>Önceki bölüm</button>
          <button type="button" data-record-next ${item.next === null ? 'disabled' : ''}>Sonraki bölüm</button>
          <small>${item.offset + 1}–${item.end} / ${item.total} karakter</small>
        </div>` : ''}
        ${item.original ? `<a class="keep-original" href="${esc(item.original)}" target="_blank" rel="noopener noreferrer">Google Keep’te aç</a>` : ''}
        ${item.source || item.reference ? `<details class="record-provenance">
          <summary>Kaynak bilgisi</summary>
          ${item.source ? `<p class="record-source"><span>Yerel dosya</span><code>${esc(item.source)}</code></p>` : ''}
          ${item.reference ? `<p class="record-source"><span>Defter referansı</span><code>${esc(item.reference)}</code></p>` : ''}
          ${item.imported_day ? `<p class="record-source"><span>İçe aktarım tarihi</span><time datetime="${esc(item.imported_day)}">${esc(fmtD(item.imported_day))}</time></p>` : ''}
        </details>` : ''}`;
      $('[data-record-prev]', body)?.addEventListener('click', () => openRecord(record, query, item.prev));
      $('[data-record-next]', body)?.addEventListener('click', () => openRecord(record, query, item.next));
      $('[data-linked-all]', body)?.addEventListener('click', () => document.dispatchEvent(new CustomEvent(
        'defter:notes-conversation', { detail: { path: item.distilled_notes.path, title: item.title } })));
      if (checklist) highlightNote($('.keep-checklist', body), item.body[1]);
      if (isNote) {
        const text = $('.record-markdown', body);
        for (const link of text.querySelectorAll('a')) {
          if (!/^https?:\/\//i.test(link.getAttribute('href') || '')) link.removeAttribute('href');
          else {
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
          }
        }
        highlightNote(text, item.body[1]);
      }
      const match = $('.record-text mark', body);
      if (match && match.getBoundingClientRect().bottom > detail.getBoundingClientRect().bottom - 24) {
        detail.scrollTop += match.getBoundingClientRect().top - detail.getBoundingClientRect().top - 150;
      }
    } catch (error) {
      if (!request.signal.aborted) body.textContent = 'Kaynak açılamadı. Kayıt değişmiş olabilir. Aramayı yenileyin.';
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    startSearch();
  });

  function startSearch({ preserveDetail = false } = {}) {
    searchRequest?.abort();
    if (!preserveDetail) hideDetail();
    syncLogFilters();
    searchParams = new URLSearchParams(new FormData(form));
    results.replaceChildren();
    list.scrollTop = 0;
    nextPage = null;
    more.hidden = true;
    if (!browsingNotes && !searchParams.get('q').trim()) {
      status.textContent = 'Bir arama terimi yazın.';
      return;
    }
    if (searchParams.get('from') && searchParams.get('to') &&
        searchParams.get('from') > searchParams.get('to')) {
      status.textContent = 'Başlangıç tarihi bitiş tarihinden sonra olamaz.';
      return;
    }
    if (dates) dates.open = false;
    loadResults(0);
  }

  form.addEventListener('change', event => {
    if (browsingNotes && event.target.name === 'view') {
      const mode = form.elements.view.value;
      form.elements.source.value = mode === 'archive' ? 'keep' : (mode === 'log' || mode === 'files') ? 'brain' : 'all';
      form.requestSubmit();
    } else if (event.target.name === 'source' && (browsingNotes || form.elements.q.value.trim())) {
      if (browsingNotes) form.elements.view.value = 'active';
      form.requestSubmit();
    } else if (browsingNotes && LOG_FILTERS.includes(event.target.name)) {
      form.requestSubmit();
    }
    if (dateCount && event.target.type === 'date') {
      const count = [form.elements.from.value, form.elements.to.value].filter(Boolean).length;
      dateCount.hidden = !count;
      dateCount.textContent = `· ${count}`;
    }
  });

  function openLinkedRecord() {
    const route = location.hash.match(RECORD_HASH);
    if (route?.[1] !== tab) return;
    selected?.removeAttribute('aria-current');
    selected = [...results.children].find(link => link.hash === location.hash) || null;
    selected?.setAttribute('aria-current', 'true');
    openRecord({ id: route[2], key: route[3] }, selected ? searchParams.get('q') : '');
  }

  document.addEventListener('defter:tab', event => {
    if (event.detail !== tab) return;
    const linked = location.hash.match(RECORD_HASH)?.[1] === tab;
    if (!linked) hideDetail();
    if (browsingNotes && !searchParams) startSearch({ preserveDetail: linked });
  });
  document.addEventListener('DOMContentLoaded', openLinkedRecord);
  window.addEventListener('hashchange', openLinkedRecord);
  if (browsingNotes) {
    conversationChip.addEventListener('click', () => {
      setConversation('');
      form.requestSubmit();
    });
    // "Tümünü gör" in a conversation: the log, narrowed to the notes distilled from that conversation.
    document.addEventListener('defter:notes-conversation', event => {
      form.elements.q.value = '';
      form.elements.view.value = 'log';
      form.elements.source.value = 'brain';
      for (const name of ['origin', 'kind', 'topic']) form.elements[name].value = 'all';
      syncLogFilters();
      setConversation(event.detail.path, event.detail.title);
      setTab(tab);
      startSearch();
    });
  }
  more.addEventListener('click', () => { if (nextPage !== null) loadResults(nextPage); });
  close.addEventListener('click', () => hideDetail(true));
  detail.addEventListener('keydown', event => {
    if (event.key === 'Escape') hideDetail(true);
  });
}

setupRecordView('records', 'record');
setupRecordView('notes', 'notes');
