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
  const readerLabel = browsingNotes ? $('#notes-reader-label') : null;
  const editBtn = browsingNotes ? $('#notes-edit') : null;
  const pinBtn = browsingNotes ? $('#notes-pin') : null;
  const newBtn = browsingNotes ? $('#notes-new') : null;
  const columns = $('.record-columns', $(hash));
  const list = $('.record-list', columns);
  const dates = $('.record-dates', form);
  const dateCount = $(`#${prefix}-date-count`);

  const t = (key, vars) => (window.I18N ? I18N.t(key, vars) : key);
  const count = n => {
    const loc = window.I18N?.getLang() === 'en' ? 'en-US' : 'tr-TR';
    return Number(n).toLocaleString(loc);
  };

  const KIND = {
    whatsapp: ['records.kind.whatsapp', 'wa'],
    brain_conversation: ['records.kind.ai', 'ai'],
    brain_session: ['records.kind.ai', 'ai'],
    brain_note: ['records.kind.note', 'note'],
    note: ['records.kind.note', 'note'],
    keep_note: ['records.kind.keep', 'keep'],
    email: ['records.kind.email', 'email'],
    linkedin: ['records.kind.linkedin', 'wa'],
    linkedin_connection: ['records.kind.linkedin_connection', 'wa'],
    instagram: ['records.kind.instagram', 'wa'],
  };
  const HARNESS_LABELS = {
    'claude-code': 'Claude Code',
    antigravity: 'Antigravity',
    opencode: 'OpenCode',
    codex: 'Codex',
    gemini: 'Gemini',
    'claude-web': 'Claude Web',
    'claude-export': 'Claude Export',
    chatgpt: 'ChatGPT',
    cursor: 'Cursor',
    hermes: 'Hermes',
    muse: 'Muse',
    legacy: 'Legacy',
  };
  const BRAIN_MODES = ['notes', 'distillations', 'conversations'];
  const BRAIN_MODE_KEY = 'defter.brainMode';
  const LOG_FILTERS = ['origin', 'kind', 'topic', 'conversation'];
  const CONV_FILTERS = ['harness', 'distilled', 'from', 'to'];

  const tierNotes = browsingNotes ? $('.notes-tier-notes', form) : null;
  const tierDist = browsingNotes ? $('.notes-tier-distillations', form) : null;
  const tierConv = browsingNotes ? $('.notes-tier-conversations', form) : null;
  const conversationChip = browsingNotes ? $('.notes-conversation-filter', form) : null;
  const modeButtons = browsingNotes ? [...document.querySelectorAll('[data-brain-mode]')] : [];

  let brainMode = browsingNotes ? (() => {
    try {
      const saved = localStorage.getItem(BRAIN_MODE_KEY);
      if (BRAIN_MODES.includes(saved)) return saved;
    } catch {}
    return 'notes';
  })() : 'notes';

  let searchParams;
  let total = null;
  let nextPage;
  let searchRequest;
  let detailRequest;
  let selected;
  let loadedRecords = [];
  let lastOpenedRecord = null;
  let lastOpenedQuery = '';
  let lastOpenedOffset = null;
  let currentItem = null;
  let editState = null;
  let lastConvFacets = null;
  let lastNoteFacets = null;

  function harnessLabel(slug) {
    if (!slug) return t('records.kind.ai');
    const key = String(slug).toLowerCase();
    if (HARNESS_LABELS[key]) return HARNESS_LABELS[key];
    return key.split(/[-_]/).map(p => (p ? p[0].toUpperCase() + p.slice(1) : '')).join(' ');
  }

  function modeHash(mode = brainMode) {
    if (!browsingNotes) return hash;
    return mode === 'notes' ? '#notes' : `#notes/${mode}`;
  }

  function brainModeFromHash(h = location.hash) {
    if (!browsingNotes || typeof BRAIN_HASH === 'undefined') return null;
    const m = h.match(BRAIN_HASH);
    return m ? (m[1] || m[2]) : null;
  }

  function marked(parts) {
    const [before, hit, after] = parts;
    return esc(before) + (hit ? '<mark>' + esc(hit) + '</mark>' : '') + esc(after);
  }

  function label(record) {
    if (record.kind === 'brain_conversation' || record.kind === 'brain_session') {
      return `<span class="record-kind record-ai">${esc(harnessLabel(record.harness))}</span>`;
    }
    const [key, color] = KIND[record.kind] || ['records.kind.note', 'note'];
    return `<span class="record-kind record-${color}">${esc(t(key))}</span>`;
  }

  function dateLabel(record) {
    if (record.kind === 'keep_note' && !record.has_edit_date) {
      return t('records.imported_short', { date: fmtD(record.day) });
    }
    return [fmtD(record.day), record.time].filter(Boolean).join(' · ');
  }

  function noteTags(record, { origin = true } = {}) {
    if (record.kind !== 'brain_note') return '';
    const tag = (text, extra = '') => `<span class="note-tag${extra}">${esc(text)}</span>`;
    return [
      record.topic && tag(record.topic, ' note-topic'),
      record.note_kind && tag(t('notes.kind.' + record.note_kind) || record.note_kind),
      origin && record.note_origin && tag(t('notes.origin.' + record.note_origin) || record.note_origin,
        ` note-origin-${esc(record.note_origin)}`),
    ].filter(Boolean).join('');
  }

  function chatTags(record) {
    if (record.kind !== 'brain_conversation' && record.kind !== 'brain_session') return '';
    const parts = [];
    if (record.model) {
      parts.push(`<span class="note-tag chat-model">${esc(record.model)}</span>`);
    }
    if (record.distilled_count > 0) {
      parts.push(`<span class="note-tag chat-distilled">${esc(t('notes.distilled_badge', { n: count(record.distilled_count) }))}</span>`);
    }
    return parts.join('');
  }

  function recordMeta(record) {
    return `<span class="record-meta">${label(record)}<time datetime="${esc(record.day)}">${esc(dateLabel(record))}</time>
      ${record.pinned ? `<span class="note-pinned-pill">${esc(t('records.pinned'))}</span>` : ''}${record.archived ? `<span>${esc(t('records.archived'))}</span>` : ''}${noteTags(record)}${chatTags(record)}</span>`;
  }

  // A distilled note links to the conversation it came from; a conversation lists the notes distilled from it.
  function sourceConversation(item) {
    const source = item.source_conversation;
    if (!source) return '';
    if (!source.record) {
      return `<p class="record-linked-source record-byline">${esc(t('records.missing_source_chat'))} <code>${esc(source.path)}</code></p>`;
    }
    const { id, key, title } = source.record;
    const targetTab = browsingNotes ? 'notes' : 'records';
    return `<p class="record-linked-source"><a href="#${targetTab}/${esc(id)}/${esc(key)}">${esc(t('records.go_source_chat'))}</a>
      <span>${esc(title || t('records.untitled_chat'))}</span></p>`;
  }

  function distilledNotes(item) {
    const linked = item.distilled_notes;
    if (!linked?.total) return '';
    return `<section class="record-linked" aria-label="${esc(t('records.linked_distillations', { n: count(linked.total) }))}">
      <h3>${esc(t('records.linked_distillations', { n: count(linked.total) }))}</h3>
      <ul>${linked.items.map(note => `<li><a href="#notes/${esc(note.id)}/${esc(note.key)}">${esc(note.title || t('records.untitled_note'))}</a>
        <span class="record-meta"><time datetime="${esc(note.day)}">${esc(fmtD(note.day))}</time>${noteTags(note, { origin: false })}</span></li>`).join('')}</ul>
      ${linked.total > linked.items.length ? `<button type="button" data-linked-all>${esc(t('records.view_all_linked', { n: count(linked.total) }))}</button>` : ''}
    </section>`;
  }

  function formatToolLine(line) {
    const m = String(line || '').match(/^`([^`]+)`(?:\s*[—–-]\s*(.*))?$/);
    if (!m) return `<span>${esc(line)}</span>`;
    return `<code>${esc(m[1])}</code>${m[2] ? ` <span>${esc(m[2])}</span>` : ''}`;
  }

  function renderTurns(turns) {
    return `<div class="chat-turns">${turns.map(turn => {
      if (turn.role === 'tools') {
        const lines = turn.lines || [];
        return `<details class="chat-tools">
          <summary><span>${esc(t('records.tools_summary', { n: count(lines.length) }))}</span>${turn.time ? `<time>${esc(turn.time)}</time>` : ''}</summary>
          <ul>${lines.map(ln => `<li>${formatToolLine(ln)}</li>`).join('')}</ul>
        </details>`;
      }
      const roleKey = turn.role === 'user' ? 'records.role.user'
        : turn.role === 'assistant' ? 'records.role.assistant' : 'records.role.continuation';
      return `<article class="chat-turn chat-turn-${esc(turn.role)}">
        <header><span class="chat-role">${esc(t(roleKey))}</span>${turn.time ? `<time>${esc(turn.time)}</time>` : ''}</header>
        <div class="record-markdown">${turn.html}</div>
      </article>`;
    }).join('')}</div>`;
  }

  function setConversation(path, title = '') {
    if (!conversationChip) return;
    form.elements.conversation.value = path;
    conversationChip.hidden = !path;
    conversationChip.setAttribute('aria-label', t('records.chat_filter_clear', { title: title || path }));
    conversationChip.innerHTML = path ? `<span>${esc(t('records.chat_filter', { title: title || path }))}</span><span aria-hidden="true">×</span>` : '';
  }

  function setContainerDisabled(el, disabled) {
    if (!el) return;
    el.hidden = disabled;
    for (const ctrl of el.querySelectorAll('input, select, button')) {
      if (ctrl === conversationChip) continue;
      ctrl.disabled = disabled;
    }
  }

  function syncPlaceholder() {
    if (!browsingNotes) return;
    const key = brainMode === 'distillations' ? 'notes.placeholder.distillations'
      : brainMode === 'conversations' ? 'notes.placeholder.conversations' : 'notes.placeholder';
    const text = t(key);
    form.elements.q.placeholder = text;
    form.elements.q.setAttribute('aria-label', text);
  }

  function syncBrainControls() {
    if (!browsingNotes) return;
    for (const btn of modeButtons) {
      const on = btn.dataset.brainMode === brainMode && !BRAIN_CHECK_HASH.test(location.hash);
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-selected', String(on));
    }
    setContainerDisabled(tierNotes, brainMode !== 'notes');
    setContainerDisabled(tierDist, brainMode !== 'distillations');
    setContainerDisabled(tierConv, brainMode !== 'conversations');
    if (brainMode !== 'distillations') setConversation('');
    if (tierDist) {
      for (const name of ['origin', 'kind', 'topic']) {
        form.elements[name].classList.toggle('on', form.elements[name].value !== 'all');
      }
    }
    if (tierConv) {
      form.elements.harness.classList.toggle('on', form.elements.harness.value !== 'all');
    }
    syncPlaceholder();
  }

  function setBrainMode(mode, { updateHash = true, preserveDetail = false, runSearch = true } = {}) {
    if (!browsingNotes) return;
    const target = BRAIN_MODES.includes(mode) ? mode : 'notes';
    brainMode = target;
    try { localStorage.setItem(BRAIN_MODE_KEY, target); } catch {}
    syncBrainControls();
    if (updateHash && !preserveDetail && location.hash.match(RECORD_HASH)?.[1] !== 'notes' &&
        !BRAIN_CHECK_HASH.test(location.hash)) {
      const next = modeHash(target);
      if (location.hash !== next) history.replaceState(null, '', next);
    }
    if (runSearch) startSearch({ preserveDetail });
  }

  function showNoteFacets(facets) {
    lastNoteFacets = facets;
    const counts = name => new Map((facets[name] || []).map(facet => [facet.value, facet.count]));
    for (const name of ['origin', 'kind']) {
      const found = counts(name);
      for (const option of form.elements[name].options) {
        if (option.value === 'all') {
          option.textContent = t(`notes.${name}.all`);
        } else {
          option.textContent = `${t(`notes.${name}.${option.value}`)} (${count(found.get(option.value) || 0)})`;
        }
      }
    }
    const topic = form.elements.topic;
    const current = topic.value;
    const topics = counts('topic');
    if (current !== 'all' && !topics.has(current)) topics.set(current, 0);
    topic.replaceChildren(new Option(t('notes.topic.all'), 'all'),
      ...[...topics].map(([value, n]) => new Option(`${value} (${count(n)})`, value)));
    topic.value = current;
  }

  function showConversationFacets(facets) {
    lastConvFacets = facets;
    const harness = form.elements.harness;
    const current = harness.value;
    const harnesses = new Map((facets.harness || []).map(f => [f.value, f.count]));
    if (current !== 'all' && !harnesses.has(current)) harnesses.set(current, 0);
    harness.replaceChildren(new Option(t('notes.harness.all'), 'all'),
      ...[...harnesses].map(([value, n]) => new Option(`${harnessLabel(value)} (${count(n)})`, value)));
    harness.value = current;
    harness.classList.toggle('on', current !== 'all');

    const dist = new Map((facets.distilled || []).map(f => [f.value, f.count]));
    const yesN = dist.get('yes') || 0;
    const noN = dist.get('no') || 0;
    const allN = yesN + noN;
    const allSpan = $('[data-distilled-label="all"]', form);
    const yesSpan = $('[data-distilled-label="yes"]', form);
    const noSpan = $('[data-distilled-label="no"]', form);
    if (allSpan) allSpan.textContent = `${t('notes.distilled.all')} (${count(allN)})`;
    if (yesSpan) yesSpan.textContent = `${t('notes.distilled.yes')} (${count(yesN)})`;
    if (noSpan) noSpan.textContent = `${t('notes.distilled.no')} (${count(noN)})`;
  }

  function hasUnsavedEdits() {
    if (!editState) return false;
    const area = $('.note-editor-area', body);
    const titleInput = $('.note-editor-title', body);
    const pinInput = $('.note-editor-pin input', body);
    if (editState.mode === 'new') {
      return Boolean(titleInput?.value.trim() || area?.value.trim());
    }
    return (area && area.value !== editState.initialBody)
      || (pinInput && pinInput.checked !== editState.initialPinned);
  }

  function syncNoteActions() {
    if (!browsingNotes) return;
    const canEdit = Boolean(currentItem?.editable && !editState && !detail.hidden);
    if (editBtn) {
      editBtn.hidden = !canEdit;
      editBtn.disabled = false;
      editBtn.textContent = t('notes.edit');
    }
    if (pinBtn) {
      pinBtn.hidden = !canEdit;
      pinBtn.disabled = false;
      const pinned = Boolean(currentItem?.pinned);
      pinBtn.classList.toggle('on', pinned);
      pinBtn.textContent = pinned ? t('notes.unpin') : t('notes.pin');
      pinBtn.setAttribute('aria-pressed', String(pinned));
    }
  }

  function hideDetail(restoreFocus = false) {
    if (hasUnsavedEdits() && !window.confirm(t('notes.discard_confirm'))) return false;
    detailRequest?.abort();
    editState = null;
    currentItem = null;
    syncNoteActions();
    detail.hidden = true;
    columns.classList.remove('with-detail');
    if (location.hash.match(RECORD_HASH)?.[1] === tab) history.replaceState(null, '', modeHash());
    if (selected) {
      selected.removeAttribute('aria-current');
      if (restoreFocus) selected.focus({ preventScroll: true });
    } else if (restoreFocus) form.elements.q.focus({ preventScroll: true });
    selected = null;
    lastOpenedRecord = null;
    return true;
  }

  function addResult(record) {
    const link = document.createElement('a');
    link.href = `${hash}/${record.id}/${record.key}`;
    link.className = 'record-result';
    link.innerHTML = `${recordMeta(record)}
      <strong>${esc(record.title || t('records.untitled'))}</strong>
      ${record.sender ? `<span class="record-sender">${esc(record.sender)}</span>` : ''}
      ${record.preview.some(Boolean) ? `<span class="record-excerpt">${marked(record.preview)}</span>` : ''}`;
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (hasUnsavedEdits() && !window.confirm(t('notes.discard_confirm'))) return;
      editState = null;
      selected?.removeAttribute('aria-current');
      selected = link;
      selected.setAttribute('aria-current', 'true');
      history.replaceState(null, '', link.hash);
      openRecord(record, searchParams.get('q'));
    });
    results.append(link);
  }

  function updateStatusText() {
    const shown = results.childElementCount;
    if (!shown) {
      status.textContent = browsingNotes ? t(`records.empty.${brainMode}`) : t('records.empty');
      return;
    }
    if (browsingNotes) {
      const unit = t(`records.unit.${brainMode}`);
      if (total !== null && total > shown) {
        status.textContent = t('records.showing_of', { shown: count(shown), total: count(total), unit });
      } else {
        status.textContent = t('records.showing_exact', { total: count(total ?? shown), unit });
      }
    } else {
      status.textContent = t('records.showing_n', { shown: count(shown) });
    }
  }

  let loadedPage = 0;

  async function loadResults(page, { silent = false } = {}) {
    searchRequest?.abort();
    const request = searchRequest = new AbortController();
    const params = new URLSearchParams(searchParams);
    params.set('page', page);
    let endpoint = `/api/${tab}`;
    if (browsingNotes) {
      if (brainMode === 'distillations') {
        endpoint = '/api/notes';
        params.set('view', 'log');
        params.set('source', 'brain');
      } else if (brainMode === 'conversations') {
        endpoint = '/api/conversations';
      } else {
        endpoint = '/api/notes';
      }
    }
    if (!silent) {
      more.disabled = true;
      status.textContent = t('records.searching');
    }
    try {
      const response = await api(`${endpoint}?` + params, { signal: request.signal });
      if (request.signal.aborted) return;
      const activeHash = silent && page === 0
        ? (currentItem ? `#${tab}/${currentItem.id}/${currentItem.key}` : selected?.hash || null)
        : null;
      if (silent && page === 0) {
        results.replaceChildren();
        loadedRecords = [];
        selected = null;
      }
      loadedPage = page;
      response.results.forEach(record => {
        loadedRecords.push(record);
        addResult(record);
      });
      if (activeHash) {
        selected = [...results.children].find(link => link.hash === activeHash) || null;
        selected?.setAttribute('aria-current', 'true');
      }
      if (page === 0 && response.facets) {
        if (browsingNotes && brainMode === 'distillations') showNoteFacets(response.facets);
        else if (browsingNotes && brainMode === 'conversations') showConversationFacets(response.facets);
      }
      if (page === 0 && 'conversation' in response) {
        setConversation(params.get('conversation') || '', response.conversation?.title);
      }
      if (page === 0) total = response.total ?? null;
      nextPage = response.next;
      updateStatusText();
      more.hidden = nextPage === null;
    } catch (error) {
      if (!request.signal.aborted && !silent) status.textContent = t('records.error');
    } finally {
      if (!request.signal.aborted) more.disabled = false;
    }
  }

  function highlightNote(root, hit) {
    if (!root || !hit) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const at = node.data.indexOf(hit);
      if (at === -1) continue;
      const mark = document.createElement('mark');
      const original = node.splitText(at);
      original.splitText(hit.length);
      mark.textContent = original.data;
      original.replaceWith(mark);
      const details = mark.closest('details');
      if (details) details.open = true;
      return;
    }
  }

  function sanitizeMarkdownLinks(container) {
    if (!container) return;
    for (const link of container.querySelectorAll('a')) {
      if (!/^https?:\/\//i.test(link.getAttribute('href') || '')) link.removeAttribute('href');
      else {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
    }
  }

  function mailHeaders(item) {
    const fields = [[t('records.mail_from'), item.from], [t('records.mail_to'), item.to], [t('records.mail_account'), item.account]];
    return `<dl class="record-envelope">${fields.filter(([, value]) => value).map(([term, value]) =>
      `<div><dt>${esc(term)}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`;
  }

  function keepChecklist(items) {
    return `<ul class="keep-checklist">${items.map(item => `<li><label>
      <input type="checkbox" disabled ${item.checked ? 'checked' : ''}><span>${esc(item.text)}</span>
    </label></li>`).join('')}</ul>`;
  }

  async function postJson(path, payload) {
    const r = await fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (r.status === 401) { location.href = '/login'; throw new Error('giriş'); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(data.error || String(r.status));
      err.code = data.error || 'other';
      err.status = r.status;
      throw err;
    }
    return data;
  }

  function saveErrorMessage(err) {
    if (err?.code === 'changed') return t('notes.save_changed');
    if (err?.code === 'busy') return t('notes.save_busy');
    return t('notes.save_error');
  }

  function refreshListKeepingSelection() {
    if (!browsingNotes || !searchParams) return;
    const activeHash = currentItem ? `#notes/${currentItem.id}/${currentItem.key}` : selected?.hash || null;
    startSearch({ preserveDetail: true }).then(() => {
      if (!activeHash) return;
      selected = [...results.children].find(link => link.hash === activeHash) || null;
      selected?.setAttribute('aria-current', 'true');
    });
  }

  function renderRecordDetail(item, record, query, { savedBanner = false } = {}) {
    currentItem = item;
    editState = null;
    syncNoteActions();
    if (readerLabel) {
      const isChat = item.kind === 'brain_conversation' || item.kind === 'brain_session';
      const isDist = item.kind === 'brain_note' && Boolean(item.note_origin || item.source_conversation);
      readerLabel.textContent = isChat ? t('notes.detail.conversation')
        : isDist ? t('notes.detail.distillation') : t('notes.detail');
    }
    const isMail = item.kind === 'email';
    const isNote = typeof item.html === 'string';
    const hasTurns = Array.isArray(item.turns) && item.turns.length > 0;
    const checklist = item.items?.length && item.offset === 0 && item.next === null ? keepChecklist(item.items) : '';
    const contentHtml = checklist
      ? `<div class="record-text">${checklist}</div>`
      : hasTurns
        ? renderTurns(item.turns)
        : `<div class="record-text${isNote ? ' record-markdown' : ''}">${isNote ? item.html : item.body.some(Boolean) ?
          marked(item.body) : `<span class="record-byline">${esc(t('records.no_text'))}</span>`}</div>`;

    body.innerHTML = `${savedBanner ? `<p class="note-saved-banner" role="status">${esc(t('notes.saved'))}</p>` : ''}
      ${recordMeta(item)}
      <h2>${esc(item.title || t('records.untitled'))}</h2>
      ${sourceConversation(item)}${distilledNotes(item)}
      ${isMail ? mailHeaders(item) : item.sender ? `<p class="record-byline">${esc(item.sender)}</p>` : ''}
      ${item.labels?.length ? `<p class="record-byline">${esc(item.labels.join(' · '))}</p>` : ''}
      ${isMail ? `<p class="record-extract-label">${esc(t('records.mail_excerpt'))}</p>` : ''}
      ${contentHtml}
      ${item.prev !== null || item.next !== null ? `<div class="record-pages">
        <button type="button" data-record-prev ${item.prev === null ? 'disabled' : ''}>${esc(t('records.prev_chunk'))}</button>
        <button type="button" data-record-next ${item.next === null ? 'disabled' : ''}>${esc(t('records.next_chunk'))}</button>
        <small>${esc(t('records.chars_range', { start: count(item.offset + 1), end: count(item.end), total: count(item.total) }))}</small>
      </div>` : ''}
      ${item.original ? `<a class="keep-original" href="${esc(item.original)}" target="_blank" rel="noopener noreferrer">${esc(t('records.open_keep'))}</a>` : ''}
      ${item.source || item.reference ? `<details class="record-provenance">
        <summary>${esc(t('records.provenance'))}</summary>
        ${item.source ? `<p class="record-source"><span>${esc(t('records.local_file'))}</span><code>${esc(item.source)}</code></p>` : ''}
        ${item.reference ? `<p class="record-source"><span>${esc(t('records.defter_ref'))}</span><code>${esc(item.reference)}</code></p>` : ''}
        ${item.imported_day ? `<p class="record-source"><span>${esc(t('records.imported_on'))}</span><time datetime="${esc(item.imported_day)}">${esc(fmtD(item.imported_day))}</time></p>` : ''}
      </details>` : ''}`;
    $('[data-record-prev]', body)?.addEventListener('click', () => openRecord(record, query, item.prev));
    $('[data-record-next]', body)?.addEventListener('click', () => openRecord(record, query, item.next));
    $('[data-linked-all]', body)?.addEventListener('click', () => document.dispatchEvent(new CustomEvent(
      'defter:notes-conversation', { detail: { path: item.distilled_notes.path, title: item.title } })));
    if (checklist) highlightNote($('.keep-checklist', body), item.body[1]);
    if (isNote) {
      const text = $('.record-markdown', body);
      sanitizeMarkdownLinks(text);
      highlightNote(text, item.body[1]);
      if (item.editable && text) {
        text.addEventListener('change', async event => {
          const cb = event.target;
          if (!(cb instanceof HTMLInputElement) || cb.type !== 'checkbox' || cb.dataset.taskIndex == null) return;
          const idx = Number(cb.dataset.taskIndex);
          const wanted = cb.checked;
          cb.disabled = true;
          try {
            const fresh = await postJson('/api/notes/toggle-task', {
              id: item.id, key: item.key, task_index: idx, task_key: cb.dataset.taskKey, checked: wanted,
            });
            lastOpenedRecord = { id: fresh.id, key: fresh.key };
            renderRecordDetail(fresh, lastOpenedRecord, '', { savedBanner: false });
            refreshListKeepingSelection();
          } catch (err) {
            const moved = err.code === 'changed';
            if (moved) {
              // The item is gone or reworded: show the note as it is now, so the next tick is about the right list.
              await openRecord(record, query);
              if (currentItem?.key !== item.key) return;
            }
            cb.checked = !wanted;
            cb.disabled = false;
            const existing = $('.note-editor-error', body);
            if (existing) existing.remove();
            body.insertAdjacentHTML('afterbegin', `<p class="note-editor-error" role="alert">${esc(moved ? t('notes.task_changed') : saveErrorMessage(err))}</p>`);
          }
        });
      }
    }
    if (hasTurns) {
      const turnsEl = $('.chat-turns', body);
      sanitizeMarkdownLinks(turnsEl);
      highlightNote(turnsEl, item.body[1]);
    }
    const match = $('mark', body);
    if (match && match.getBoundingClientRect().bottom > detail.getBoundingClientRect().bottom - 24) {
      detail.scrollTop += match.getBoundingClientRect().top - detail.getBoundingClientRect().top - 150;
    }
  }

  async function enterEditMode() {
    if (!currentItem?.editable) return;
    editBtn.disabled = true;
    if (pinBtn) pinBtn.disabled = true;
    try {
      const params = new URLSearchParams({ id: currentItem.id, key: currentItem.key });
      const src = await api(`/api/notes/source?${params}`);
      editState = {
        mode: 'edit',
        id: src.id,
        key: src.key,
        sha256: src.sha256,
        initialBody: src.body,
        initialPinned: Boolean(src.pinned),
      };
      syncNoteActions();
      body.innerHTML = `<form class="note-editor">
        <div class="note-editor-head">
          <span class="note-editor-path">${esc(src.note_path)}.md</span>
          <label class="note-editor-pin">
            <input type="checkbox" name="pinned" ${src.pinned ? 'checked' : ''}>
            <span>${esc(t('notes.pin_top'))}</span>
          </label>
        </div>
        <textarea class="note-editor-area" name="body" aria-label="${esc(t('notes.body_label'))}"></textarea>
        <div class="note-editor-foot">
          <button type="submit" class="note-editor-save">${esc(t('notes.save'))}</button>
          <button type="button" class="note-editor-cancel">${esc(t('notes.cancel'))}</button>
          <span class="note-editor-hint">${esc(t('notes.shortcut_hint'))}</span>
        </div>
        <p class="note-editor-error" role="alert" hidden></p>
      </form>`;
      const edForm = $('.note-editor', body);
      const area = $('.note-editor-area', edForm);
      const pinBox = $('.note-editor-pin input', edForm);
      const saveButton = $('.note-editor-save', edForm);
      const cancelButton = $('.note-editor-cancel', edForm);
      const errEl = $('.note-editor-error', edForm);
      area.value = src.body;
      area.focus();
      area.setSelectionRange(area.value.length, area.value.length);

      const cancelEdit = () => {
        if (hasUnsavedEdits() && !window.confirm(t('notes.discard_confirm'))) return;
        renderRecordDetail(currentItem, lastOpenedRecord || { id: currentItem.id, key: currentItem.key }, lastOpenedQuery);
      };
      cancelButton.addEventListener('click', cancelEdit);
      area.addEventListener('keydown', event => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
          event.preventDefault();
          edForm.requestSubmit();
        } else if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          cancelEdit();
        }
      });
      edForm.addEventListener('submit', async event => {
        event.preventDefault();
        errEl.hidden = true;
        if (!area.value.trim()) {
          errEl.textContent = t('notes.empty_error');
          errEl.hidden = false;
          return;
        }
        saveButton.disabled = true;
        saveButton.textContent = t('notes.saving');
        try {
          const fresh = await postJson('/api/notes/save', {
            id: editState.id,
            key: editState.key,
            body: area.value,
            pinned: pinBox.checked,
            sha256: editState.sha256,
          });
          lastOpenedRecord = { id: fresh.id, key: fresh.key };
          renderRecordDetail(fresh, lastOpenedRecord, '', { savedBanner: true });
          refreshListKeepingSelection();
        } catch (err) {
          saveButton.disabled = false;
          saveButton.textContent = t('notes.save');
          errEl.textContent = saveErrorMessage(err);
          errEl.hidden = false;
        }
      });
    } catch {
      syncNoteActions();
      const existing = $('.note-editor-error', body);
      if (existing) existing.remove();
      body.insertAdjacentHTML('afterbegin', `<p class="note-editor-error" role="alert">${esc(t('notes.load_edit_error'))}</p>`);
    }
  }

  async function togglePinCurrent() {
    if (!currentItem?.editable) return;
    pinBtn.disabled = true;
    if (editBtn) editBtn.disabled = true;
    try {
      const params = new URLSearchParams({ id: currentItem.id, key: currentItem.key });
      const src = await api(`/api/notes/source?${params}`);
      const fresh = await postJson('/api/notes/save', {
        id: src.id,
        key: src.key,
        body: src.body,
        pinned: !src.pinned,
        sha256: src.sha256,
      });
      lastOpenedRecord = { id: fresh.id, key: fresh.key };
      renderRecordDetail(fresh, lastOpenedRecord, '', { savedBanner: true });
      refreshListKeepingSelection();
    } catch (err) {
      syncNoteActions();
      const existing = $('.note-editor-error', body);
      if (existing) existing.remove();
      body.insertAdjacentHTML('afterbegin', `<p class="note-editor-error" role="alert">${esc(saveErrorMessage(err))}</p>`);
    }
  }

  function enterNewNoteMode() {
    if (hasUnsavedEdits() && !window.confirm(t('notes.discard_confirm'))) return;
    detailRequest?.abort();
    selected?.removeAttribute('aria-current');
    selected = null;
    currentItem = null;
    editState = { mode: 'new', initialBody: '', initialPinned: false };
    detail.hidden = false;
    columns.classList.add('with-detail');
    if (readerLabel) readerLabel.textContent = t('notes.detail.new');
    syncNoteActions();
    detail.scrollTop = 0;
    body.innerHTML = `<form class="note-editor">
      <div class="note-editor-head">
        <span class="note-editor-path">personal/lists/…</span>
        <label class="note-editor-pin">
          <input type="checkbox" name="pinned">
          <span>${esc(t('notes.pin_top'))}</span>
        </label>
      </div>
      <label class="note-editor-field">
        <span>${esc(t('notes.title_label'))}</span>
        <input class="note-editor-title" name="title" type="text" maxlength="160" placeholder="${esc(t('notes.title_placeholder'))}" required>
      </label>
      <label class="note-editor-field">
        <span>${esc(t('notes.body_label'))}</span>
        <textarea class="note-editor-area" name="body" placeholder="${esc(t('notes.body_placeholder'))}"></textarea>
      </label>
      <div class="note-editor-foot">
        <button type="submit" class="note-editor-save">${esc(t('notes.create'))}</button>
        <button type="button" class="note-editor-cancel">${esc(t('notes.cancel'))}</button>
        <span class="note-editor-hint">${esc(t('notes.shortcut_hint'))}</span>
      </div>
      <p class="note-editor-error" role="alert" hidden></p>
    </form>`;
    const edForm = $('.note-editor', body);
    const titleInput = $('.note-editor-title', edForm);
    const area = $('.note-editor-area', edForm);
    const pinBox = $('.note-editor-pin input', edForm);
    const saveButton = $('.note-editor-save', edForm);
    const cancelButton = $('.note-editor-cancel', edForm);
    const errEl = $('.note-editor-error', edForm);
    titleInput.focus();

    cancelButton.addEventListener('click', () => hideDetail(true));
    edForm.addEventListener('keydown', event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        edForm.requestSubmit();
      } else if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        hideDetail(true);
      }
    });
    edForm.addEventListener('submit', async event => {
      event.preventDefault();
      errEl.hidden = true;
      const title = titleInput.value.trim();
      if (!title) {
        errEl.textContent = t('notes.title_required');
        errEl.hidden = false;
        titleInput.focus();
        return;
      }
      saveButton.disabled = true;
      saveButton.textContent = t('notes.creating');
      try {
        const created = await postJson('/api/notes/create', {
          title,
          body: area.value,
          folder: 'personal/lists',
          pinned: pinBox.checked,
        });
        lastOpenedRecord = { id: created.id, key: created.key };
        history.replaceState(null, '', `#notes/${created.id}/${created.key}`);
        renderRecordDetail(created, lastOpenedRecord, '', { savedBanner: true });
        refreshListKeepingSelection();
      } catch (err) {
        saveButton.disabled = false;
        saveButton.textContent = t('notes.create');
        errEl.textContent = saveErrorMessage(err);
        errEl.hidden = false;
      }
    });
  }

  async function openRecord(record, query = '', offset = null) {
    lastOpenedRecord = record;
    lastOpenedQuery = query;
    lastOpenedOffset = offset;
    editState = null;
    currentItem = null;
    syncNoteActions();
    detailRequest?.abort();
    const request = detailRequest = new AbortController();
    const params = new URLSearchParams({ key: record.key, q: query });
    if (offset !== null) params.set('offset', offset);
    detail.hidden = false;
    columns.classList.add('with-detail');
    body.textContent = t('records.loading_source');
    close.focus({ preventScroll: true });
    detail.scrollTop = 0;
    try {
      const item = await api(`/api/records/${record.id}?${params}`, { signal: request.signal });
      if (request.signal.aborted) return;
      if (item.todo) {   // the todo is edited on its own page
        hideDetail();
        location.hash = '#todo';
        return;
      }
      renderRecordDetail(item, record, query);
    } catch (error) {
      if (!request.signal.aborted) body.textContent = t('records.open_error');
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    startSearch();
  });

  function startSearch({ preserveDetail = false } = {}) {
    searchRequest?.abort();
    if (!preserveDetail && !hideDetail()) return Promise.resolve();
    syncBrainControls();
    searchParams = new URLSearchParams(new FormData(form));
    results.replaceChildren();
    loadedRecords = [];
    list.scrollTop = 0;
    nextPage = null;
    more.hidden = true;
    if (!browsingNotes && !searchParams.get('q').trim()) {
      status.textContent = t('records.enter_query');
      return Promise.resolve();
    }
    if (searchParams.get('from') && searchParams.get('to') &&
        searchParams.get('from') > searchParams.get('to')) {
      status.textContent = t('records.invalid_dates');
      return Promise.resolve();
    }
    if (dates) dates.open = false;
    return loadResults(0);
  }

  form.addEventListener('change', event => {
    if (browsingNotes && brainMode === 'notes' && event.target.name === 'view') {
      form.requestSubmit();
    } else if (event.target.name === 'source' && (browsingNotes || form.elements.q.value.trim())) {
      if (browsingNotes && brainMode === 'notes') form.elements.view.value = 'active';
      form.requestSubmit();
    } else if (browsingNotes && brainMode === 'distillations' && LOG_FILTERS.includes(event.target.name)) {
      form.requestSubmit();
    } else if (browsingNotes && brainMode === 'conversations' && CONV_FILTERS.includes(event.target.name)) {
      if (dateCount && event.target.type === 'date') {
        const n = [form.elements.from.value, form.elements.to.value].filter(Boolean).length;
        dateCount.hidden = !n;
        dateCount.textContent = `· ${n}`;
      }
      form.requestSubmit();
    } else if (!browsingNotes && dateCount && event.target.type === 'date') {
      const n = [form.elements.from.value, form.elements.to.value].filter(Boolean).length;
      dateCount.hidden = !n;
      dateCount.textContent = `· ${n}`;
    }
  });

  if (browsingNotes) {
    for (const btn of modeButtons) {
      btn.addEventListener('click', () => setBrainMode(btn.dataset.brainMode));
    }
  }

  function openLinkedRecord() {
    if (browsingNotes) {
      const hashedMode = brainModeFromHash();
      if (hashedMode && hashedMode !== brainMode) {
        setBrainMode(hashedMode, { updateHash: false });
        return;
      }
    }
    const route = location.hash.match(RECORD_HASH);
    if (route?.[1] !== tab) return;
    selected?.removeAttribute('aria-current');
    selected = [...results.children].find(link => link.hash === location.hash) || null;
    selected?.setAttribute('aria-current', 'true');
    openRecord({ id: route[2], key: route[3] }, selected ? (searchParams?.get('q') || '') : '');
  }

  document.addEventListener('defter:tab', event => {
    if (event.detail !== tab) return;
    const linked = location.hash.match(RECORD_HASH)?.[1] === tab;
    if (!linked) hideDetail();
    if (browsingNotes) {
      const hashedMode = brainModeFromHash();
      const targetMode = hashedMode || brainMode;
      const modeChanged = targetMode !== brainMode;
      if (modeChanged || !searchParams) {
        setBrainMode(targetMode, { updateHash: !linked, preserveDetail: linked, runSearch: true });
      } else if (!linked && !BRAIN_CHECK_HASH.test(location.hash)) {
        const next = modeHash(brainMode);
        if (location.hash !== next) history.replaceState(null, '', next);
      }
    }
  });
  document.addEventListener('defter:focus', event => {
    if (event.detail !== tab || editState || loadedPage > 0) return;
    if (form.contains(document.activeElement)) return;
    if (browsingNotes && BRAIN_CHECK_HASH.test(location.hash)) return;
    if (!searchParams) return;
    if (!browsingNotes && !(searchParams.get('q') || '').trim()) return;
    loadResults(0, { silent: true });
  });
  document.addEventListener('defter:brain-check', syncBrainControls);
  document.addEventListener('DOMContentLoaded', openLinkedRecord);
  window.addEventListener('hashchange', openLinkedRecord);
  window.addEventListener('defter:lang', () => {
    syncPlaceholder();
    if (browsingNotes && brainMode === 'distillations' && lastNoteFacets) showNoteFacets(lastNoteFacets);
    if (browsingNotes && brainMode === 'conversations' && lastConvFacets) showConversationFacets(lastConvFacets);
    if (loadedRecords.length) {
      const currentHash = selected?.hash || null;
      results.replaceChildren();
      selected = null;
      for (const record of loadedRecords) {
        addResult(record);
        if (currentHash && results.lastElementChild.hash === currentHash) {
          selected = results.lastElementChild;
          selected.setAttribute('aria-current', 'true');
        }
      }
    }
    if (searchParams) updateStatusText();
    if (!detail.hidden && lastOpenedRecord && !editState) openRecord(lastOpenedRecord, lastOpenedQuery, lastOpenedOffset);
    else syncNoteActions();
  });

  if (browsingNotes) {
    editBtn?.addEventListener('click', enterEditMode);
    pinBtn?.addEventListener('click', togglePinCurrent);
    newBtn?.addEventListener('click', enterNewNoteMode);
    conversationChip.addEventListener('click', () => {
      setConversation('');
      form.requestSubmit();
    });
    // "View all" in a conversation: switch to Distillations narrowed to that conversation.
    document.addEventListener('defter:notes-conversation', event => {
      form.elements.q.value = '';
      for (const name of ['origin', 'kind', 'topic']) form.elements[name].value = 'all';
      brainMode = 'distillations';
      try { localStorage.setItem(BRAIN_MODE_KEY, 'distillations'); } catch {}
      syncBrainControls();
      setConversation(event.detail.path, event.detail.title);
      history.replaceState(null, '', '#notes/distillations');
      setTab(tab);
      startSearch();
    });
  }
  more.addEventListener('click', () => { if (nextPage !== null) loadResults(nextPage); });
  close.addEventListener('click', () => hideDetail(true));
  detail.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !editState) hideDetail(true);
  });
}

setupRecordView('records', 'record');
setupRecordView('notes', 'notes');
