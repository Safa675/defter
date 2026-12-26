'use strict';

// Lists that the weekly check writes: facts corrected in the notes. They share the Brain tab with the record views.
(() => {
  const panel = $('#brain-checks'), form = $('#notes-form'), columns = $('.record-columns', $('#notes'));
  const buttons = [...document.querySelectorAll('[data-brain-check]')];
  const tr = (k, v) => I18N.t(k, v), pick = (o, k) => I18N.pick(o, k);
  const cache = {};
  let view = null;

  const link = (item, text) => item.link ? `<a href="${esc(item.link)}">${esc(text)}</a>` : `<span>${esc(text)}</span>`;
  const file = path => path.startsWith('distillations/') ? tr('checks.record')
    : path.startsWith('core/') ? tr('checks.profile') : path.replace(/^notes\//, '').replace(/\.md$/, '');
  const day = d => d ? `<time datetime="${esc(d)}">${esc(fmtD(d))}</time>` : '';

  // ---------------------------------------------------------------- corrections
  function changes(edits) {
    const seen = new Map();   // the same words changed on two pages are one change
    for (const e of edits) seen.set(`${e.old}\n${e.new}`, e);
    return [...seen.values()].map(e => `<dl class="check-change">
      <dt>${tr('checks.facts.was')}</dt><dd class="check-was">${esc(e.old)}</dd>
      <dt>${tr('checks.facts.now')}</dt><dd>${esc(e.new)}</dd></dl>`).join('');
  }

  const corrected = (e, editable) => `<li class="check-${e.state}">
    <div class="check-head"><strong>${esc(pick(e, 'fact'))}</strong>${day(e.at)}</div>
    ${changes(e.edits)}
    <p>${esc(pick(e, 'why'))}</p>
    <p class="check-note">${tr('checks.source.' + e.source)}: ${link(e.winner, e.winner.text)} · ${day(e.winner.day)}</p>
    <div class="check-foot">
      <span class="check-note">${tr('checks.page')}: ${e.edits.map(x => link(x, file(x.path))).join(', ')}</span>
      ${e.state === 'undone' ? `<span class="note-tag">${esc(tr('checks.facts.undone', { date: fmtD(e.undone) }))}</span>`
        : editable ? `<button type="button" data-undo="${esc(e.id)}">${tr('checks.facts.undo')}</button>` : ''}
    </div>
  </li>`;

  const unclear = e => `<li>
    <div class="check-head"><strong>${esc(pick(e, 'fact'))}</strong>${day(e.at)}</div>
    <ul class="check-says">${e.statements.map(s => `<li>${esc(s.text)}
      <span class="check-note">${link(s, file(s.path))} · ${day(s.day)}</span></li>`).join('')}</ul>
    ${pick(e, 'why') ? `<p>${esc(pick(e, 'why'))}</p>` : ''}
  </li>`;

  function corrections(data) {
    const open = data.entries.filter(e => e.state === 'unclear'), done = data.entries.filter(e => e.state !== 'unclear');
    return `<p class="muted">${tr('checks.facts.intro')}</p>
      <h2>${tr('checks.facts.corrected')} (${done.length})</h2>
      ${done.length ? `<ul class="check-list">${done.map(e => corrected(e, data.editable)).join('')}</ul>`
        : `<p class="muted">${tr('checks.facts.none')}</p>`}
      ${open.length ? `<h2>${tr('checks.facts.unclear')} (${open.length})</h2>
        <p class="muted">${tr('checks.facts.unclear_intro')}</p>
        <ul class="check-list">${open.map(unclear).join('')}</ul>` : ''}`;
  }

  const VIEWS = { corrections };

  // ---------------------------------------------------------------- showing and changing
  function render() {
    const data = cache[view];
    if (!data) return;
    const run = data.last_run ? tr('checks.last_run', { date: fmtD(data.last_run) }) : tr('checks.never');
    panel.innerHTML = `${VIEWS[view](data)}<p class="check-note check-run">${esc(run)}</p>`;
  }

  async function load() {
    const wanted = view;
    try {
      const data = await api(`/api/brain/${wanted}`);
      cache[wanted] = data;
      if (view === wanted) render();
    } catch {
      if (view === wanted && !cache[wanted]) panel.innerHTML = `<p class="check-error" role="alert">${tr('checks.error')}</p>`;
    }
  }

  async function change(path, body, item) {
    item.querySelector('.check-error')?.remove();
    const controls = [...item.querySelectorAll('button, select')];
    controls.forEach(c => { c.disabled = true; });
    let code = 'other';
    try {
      const r = await fetch(`/api/brain/${path}`, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (r.ok) { await load(); return; }
      if (r.status === 409) code = (await r.json()).error;
    } catch {}
    controls.forEach(c => { c.disabled = false; });
    const known = ['changed', 'dirty', 'busy', 'mirror', 'missing'].includes(code) ? code : 'other';
    item.insertAdjacentHTML('beforeend', `<p class="check-error" role="alert">${tr('checks.refused.' + known)}</p>`);
  }

  panel.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button?.dataset.undo) {
      if (!button.dataset.sure) {   // an undone correction is not made again, so one stray click must not do it
        button.dataset.sure = '1';
        button.classList.add('bad');
        button.textContent = tr('checks.facts.undo_sure');
        return;
      }
      button.textContent = tr('checks.saving');
      change('corrections/undo', { id: button.dataset.undo }, button.closest('li'));
    }
  });

  function show(next) {
    view = next;
    form.hidden = columns.hidden = Boolean(view);
    panel.hidden = !view;
    for (const b of buttons) {
      b.classList.toggle('on', b.dataset.brainCheck === view);
      b.setAttribute('aria-selected', String(b.dataset.brainCheck === view));
    }
    document.dispatchEvent(new CustomEvent('defter:brain-check'));   // the record views own the other buttons
    if (!view) return;
    panel.textContent = '';
    panel.scrollTop = 0;
    render();
    load();
  }

  function follow() {
    const next = location.hash.match(BRAIN_CHECK_HASH)?.[1] || null;
    if (next ? next !== view : view) show(next);
  }

  for (const b of buttons) b.addEventListener('click', () => {
    history.pushState(null, '', `#notes/${b.dataset.brainCheck}`);
    follow();
  });
  // Before the record views hear the click: they keep the address of a check as long as one is open.
  $('.brain-subtabs').addEventListener('click', event => {
    if (view && event.target.closest('[data-brain-mode]')) {
      history.pushState(null, '', '#notes');
      follow();
    }
  }, true);
  document.addEventListener('defter:tab', follow);
  window.addEventListener('hashchange', follow);
  window.addEventListener('popstate', follow);
  window.addEventListener('defter:lang', render);
})();
