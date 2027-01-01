'use strict';

// Lists that the weekly checks write: facts corrected in the notes, and big decisions with what became of them. They
// share the Brain tab with the record views.
(() => {
  const panel = $('#brain-checks'), form = $('#notes-form'), columns = $('.record-columns', $('#notes'));
  const buttons = [...document.querySelectorAll('[data-brain-check]')];
  const tr = (k, v) => I18N.t(k, v), pick = (o, k) => I18N.pick(o, k);
  const cache = {};
  let view = null;

  const link = (item, text) => item.link ? `<a href="${esc(item.link)}">${esc(text)}</a>` : `<span>${esc(text)}</span>`;
  const file = path => path.startsWith('distillations/') ? tr('checks.type.record')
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

  // ---------------------------------------------------------------- decisions
  const VERDICTS = ['none', 'held', 'reversed'];
  const source = x => `${link(x, x.title)} <span class="check-note">${tr('checks.type.' + x.type)} · ${day(x.day)}</span>`;
  const row = (key, html) => html ? `<dt>${tr(key)}</dt><dd>${html}</dd>` : '';

  function decision(e, editable) {
    const open = e.verdict === 'none', by = e.verdict === 'reversed' && e.evidence.find(x => x.replaces);
    const others = e.evidence.filter(x => x !== by);
    const facts = row('checks.decisions.reason', esc(pick(e, 'reason')))
      + (open ? row('checks.decisions.sign', esc(pick(e, 'sign'))) + row('checks.decisions.check', day(e.check)) : '')
      + (open || e.owner ? '' : row('checks.decisions.why', esc(pick(e, 'why'))))
      + (by ? row('checks.decisions.replaced', source(by)) : '')
      + (open || !others.length ? '' : row('checks.decisions.evidence', others.map(source).join('<br>')));
    const verdict = editable ? `<label class="check-note">${tr('checks.decisions.set')}
        <select data-verdict="${esc(e.id)}">${VERDICTS.map(v =>
          `<option value="${v}"${v === e.verdict ? ' selected' : ''}>${tr('checks.verdict.' + v)}</option>`).join('')}${
          e.owner ? `<option value="auto">${tr('checks.verdict.auto')}</option>` : ''}</select></label>` : '';
    return `<li>
      <div class="check-head"><strong>${link(e, pick(e, 'title'))}</strong>
        <span class="note-tag check-${e.verdict}">${tr('checks.verdict.' + e.verdict)}</span>${day(e.date)}</div>
      <dl class="check-change check-facts">${facts}</dl>
      <div class="check-foot">
        ${e.owner ? `<span class="check-note">${esc(tr('checks.decisions.owner', { date: fmtD(e.owner) }))}</span>` : ''}
        ${verdict}
        ${editable ? `<button type="button" data-remove="${esc(e.id)}">${tr('checks.decisions.remove')}</button>` : ''}
      </div>
    </li>`;
  }

  function decisions(data) {
    const on = data.entries.filter(e => !e.removed), off = data.entries.filter(e => e.removed);
    const counts = ['held', 'reversed', 'none'].map(v =>
      `${tr('checks.verdict.' + v)}: ${on.filter(e => e.verdict === v).length}`).join(' · ');
    return `<p class="muted">${tr('checks.decisions.intro')}</p>
      ${on.length ? `<p class="check-note">${counts}</p><ul class="check-list">${on.map(e => decision(e, data.editable)).join('')}</ul>`
        : `<p class="muted">${tr('checks.decisions.none')}</p>`}
      ${off.length ? `<details class="check-removed"><summary>${tr('checks.decisions.removed')} (${off.length})</summary>
        <ul class="check-list">${off.map(e => `<li><div class="check-foot"><span class="check-note">${esc(pick(e, 'title'))}</span>
          ${data.editable ? `<button type="button" data-restore="${esc(e.id)}">${tr('checks.decisions.restore')}</button>` : ''}</div></li>`).join('')}</ul></details>` : ''}`;
  }

  const VIEWS = { corrections, decisions };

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
    } else if (button?.dataset.remove) {
      change('decisions/remove', { id: button.dataset.remove, removed: true }, button.closest('li'));
    } else if (button?.dataset.restore) {
      change('decisions/remove', { id: button.dataset.restore, removed: false }, button.closest('li'));
    }
  });

  panel.addEventListener('change', event => {
    const select = event.target.closest('select[data-verdict]');
    if (select) change('decisions/verdict', { id: select.dataset.verdict, verdict: select.value }, select.closest('li'));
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
  document.addEventListener('defter:focus', event => {
    if (event.detail === 'notes' && view) load();
  });
  window.addEventListener('hashchange', follow);
  window.addEventListener('popstate', follow);
  window.addEventListener('defter:lang', render);
})();
