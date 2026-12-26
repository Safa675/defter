'use strict';
/* People: who you talked to lately, one page per person (#people/<id>), and the "Same person?" list (#mx). */

const loadPeople = (() => {
  const tr = (k, v) => I18N.t(k, v);
  const src = kind => { const key = 'src.' + kind, name = tr(key); return name === key ? kind : name; };
  const box = $('#person'), home = $('#people-home'), list = $('#people-list');
  const status = $('#people-status'), retry = $('#people-retry');
  let people = null, person = null, matches = null, mxStatus = 'pending', turn = 0;

  // ---------------------------------------------------------------- list and person page
  const recordHref = r => `#${r.kind === 'brain_note' ? 'notes' : 'records'}/${r.event}/${r.key}`;

  function ago(day, today) {
    const n = Math.round((toT(today) - toT(day)) / DAY);
    if (n < 1) return tr('career.today');
    if (n === 1) return tr('career.yesterday');
    return n < 60 ? tr('career.days_ago', { n }) : fmtD(day);
  }
  const channel = last => src(last.channel);
  const direction = last => tr(last.direction === 'out' ? 'people.last_out' : 'people.last_in');

  function renderList() {
    list.innerHTML = people.people.map(p => `<li><a href="#people/${p.id}">
      <strong>${esc(p.name)}</strong>
      <span>${p.last ? `${esc(channel(p.last))} · ${direction(p.last)}` : ''}</span>
      <time${p.last ? ` datetime="${p.last.day}" title="${esc(fmtD(p.last.day))}"` : ''}>${p.last ? esc(ago(p.last.day, people.today)) : ''}</time>
    </a></li>`).join('') || `<li class="empty">${tr('people.empty')}</li>`;
  }

  function renderPerson() {
    const p = person, last = p.last;
    box.innerHTML = `<a class="people-back" href="#people">← ${tr('people.title')}</a>
      <div class="person-head"><h1 class="page-title" tabindex="-1">${esc(p.name)}</h1>
        <button type="button" data-timeline="${p.id}">${tr('people.timeline')}</button></div>
      <h2 class="macro-days-title">${tr('people.last')}</h2>
      ${last ? `<p class="person-last"><strong>${esc(ago(last.day, p.today))}</strong>
        <span>${esc(fmtD(last.day))} · ${esc(channel(last))} · ${direction(last)}</span>
        <a href="${recordHref(last)}">${tr('people.open_message')}</a></p>` : `<p class="muted">${tr('people.no_contact')}</p>`}
      <h2 class="macro-days-title">${tr('people.records')}</h2>
      ${p.records.length ? `<ul class="person-records">${p.records.map(r => `<li><a href="${recordHref(r)}">
          <span>${esc(r.title || tr('people.untitled'))}</span>
          <small>${esc(fmtD(r.day))}${r.topic ? ` · ${esc(r.topic)}` : ''}</small></a></li>`).join('')}</ul>
        ${p.records_total > p.records.length ? `<p class="muted">${tr('people.records_more', { n: p.records.length, total: p.records_total })}</p>` : ''}`
        : `<p class="muted">${tr('people.no_records')}</p>`}`;
  }

  box.addEventListener('click', e => {
    const id = e.target.closest('[data-timeline]')?.dataset.timeline;
    if (id) { setTab('tl'); openPerson(id); }
  });

  // ---------------------------------------------------------------- same person?
  const SEGMENTS = ['pending', 'auto', 'dismissed', 'same', 'different', 'all'];
  const pct = x => I18N.getLang() === 'tr' ? `%${Math.round(x * 100)}` : `${Math.round(x * 100)}%`;
  const source = s => `<span class="src">${esc(src(s.kind))}</span>`;
  const method = m => tr('match.m.' + (m || 'manual'));
  const totals = t => Object.entries(t || {}).filter(([, n]) => n).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => {
      const key = 'match.total.' + k, text = tr(key, { n: fmtN(n) });
      if (text === key) return `${fmtN(n)} ${k}`;
      return n === 1 && I18N.getLang() === 'en' ? text.replace(/s$/, '') : text;
    }).join(' · ');

  async function loadMatches() {
    matches = await api(`/api/matches?status=${mxStatus}`);
    renderMatches();
  }

  function renderMatches() {
    const count = k => k === 'all' ? Object.values(matches.counts).reduce((a, b) => a + b, 0) : matches.counts[k] || 0;
    $('#mx-seg').innerHTML = SEGMENTS.map(k => `<button type="button" data-st="${k}" class="${k === mxStatus ? 'on' : ''}"
      aria-pressed="${k === mxStatus}">${tr('match.seg.' + k)} ${count(k)}</button>`).join('');
    $('#mx-list').innerHTML = matches.items.map(card).join('') || `<div class="empty">${tr('match.empty')}</div>`;
    // The content policy blocks inline style attributes, so widths are set from script.
    for (const el of document.querySelectorAll('#mx-list .conf i')) el.style.width = el.dataset.w + '%';
    $('#mx-hist').innerHTML = matches.history.map(h => `<div class="hist ${h.undone_at ? 'undone' : ''}">
      <span class="d">${esc(h.at.slice(0, 16).replace('T', ' '))}</span>
      <span class="st st-${h.verdict}">${tr('match.verdict.' + h.verdict)}</span>
      ${h.actor === 'auto' ? `<span class="via-auto" title="${esc(h.batch || '')}">${tr('match.st.auto')} · ${esc(method(h.method))}${h.confidence != null ? ` · ${pct(h.confidence)}` : ''}</span>` : ''}
      <span class="grow">${esc(h.a.name)} <small>${esc(src(h.a.kind))}</small> ↔ ${esc(h.b.name)} <small>${esc(src(h.b.kind))}</small></span>
      ${h.undone_at ? `<small>${tr('match.undone')}</small>` : `<button type="button" data-undo="${h.id}">${tr('match.undo')}</button>`}</div>`).join('')
      || `<div class="empty">${tr('match.no_history')}</div>`;
  }

  // Where the two records turn up together: shared groups, shared contacts, the same days.
  function together(ev) {
    const t = ev?.together;
    if (!t) return '';
    const chip = (n, key, title) => n ? `<span class="ev" title="${esc(title)}">${tr(key, { n })}</span>` : '';
    const chips = chip(t.groups, 'match.ev.groups', t.names.groups.join(', '))
      + chip(t.contacts, 'match.ev.contacts', t.names.contacts.join(', '))
      + chip(t.days, 'match.ev.days', tr('match.ev.days_hint', { n: t.expected_days }))
      + (ev.tag_clash ? `<span class="ev ev-against">${tr('match.ev.tag_clash')}</span>` : '');
    return `<div class="evs">${chips || `<span class="ev ev-none">${tr('match.ev.none')}</span>`}</div>`;
  }

  function card(c) {
    const side = s => `<div class="side"><div class="nm">${source(s)} ${esc(s.name)}</div>
      <div class="meta">${totals(s.totals) || tr('match.no_totals')}${s.first ? ` · ${s.first.slice(0, 7)} → ${s.last.slice(0, 7)}` : ''}</div>
      ${s.group_size > 1 ? `<div class="meta">${esc(tr('match.group', { name: s.group, n: s.group_size }))}</div>` : ''}
      <button type="button" class="link" data-person="${s.person}">${tr('match.open')}</button></div>`;
    const pair = esc(JSON.stringify({ a: c.a, b: c.b }));
    const decide = (verdict, look, label) => `<button type="button" class="${look}" data-decide="${verdict}" data-pair='${pair}'>${tr(label)}</button>`;
    const acts = c.status === 'pending' ? decide('same', 'ok', 'match.same') + decide('different', 'bad', 'match.different')
      : c.status === 'auto' && !c.decision_id ? decide('different', 'bad', 'match.split')
        : c.status === 'blocked' ? '' : `<button type="button" data-undo="${c.decision_id}">${tr('match.undo')}</button>`;
    const why = c.decided_by === 'auto' && c.auto_method
      ? `<div><small class="via-auto">${tr('match.st.auto')}: ${esc(method(c.auto_method))} · ${pct(c.auto_confidence || 0)}</small></div>` : '';
    return `<div class="mcard">${side(c.a)}
      <div class="mid"><div class="st st-${c.status}">${tr('match.st.' + c.status)}</div>
        <div>${esc(method(c.method))}</div><div class="conf"><i data-w="${Math.round(c.confidence * 100)}"></i></div>
        <small>${tr('match.confidence', { n: pct(c.confidence) })}${c.also.length ? ` · ${tr('match.also', { n: c.also.length })}` : ''}</small>${together(c.evidence)}${why}</div>
      ${side(c.b)}<div class="acts">${acts}</div></div>`;
  }

  $('#mx').addEventListener('click', async e => {
    const t = e.target.closest('button');
    if (!t) return;
    if (t.dataset.st) { mxStatus = t.dataset.st; return loadMatches(); }
    if (t.dataset.person) return openPerson(t.dataset.person);
    if (t.dataset.undo) { t.disabled = true; await post(`/api/decision/${t.dataset.undo}/undo`, {}); return afterDecision(null); }
    if (t.dataset.decide) {
      const p = JSON.parse(t.dataset.pair);
      t.disabled = true;
      await post('/api/decision', { a: p.a, b: p.b, verdict: t.dataset.decide });
      return afterDecision(null);
    }
  });

  // ---------------------------------------------------------------- opening the tab
  /** jump: false refreshes what is open (after a decision) without moving the page. */
  async function load({ jump = true } = {}) {
    const uid = location.hash.match(PEOPLE_HASH)?.[1], mine = ++turn;
    home.hidden = !!uid;
    box.hidden = !uid;
    if (jump) $('#people').scrollTop = 0;
    if (uid && person?.id !== uid) box.innerHTML = '';
    const blank = uid ? person?.id !== uid : !people;
    retry.hidden = true;
    status.hidden = !blank;
    if (blank) status.textContent = tr('people.loading');
    try {
      if (uid) {
        const data = await api(`/api/people/${uid}`);
        if (mine !== turn) return;
        person = data;
        if (data.id !== uid) history.replaceState(null, '', `#people/${data.id}`);  // an ID from before a merge
        renderPerson();
      } else {
        const [data] = await Promise.all([api('/api/people'), loadMatches()]);
        if (mine !== turn) return;
        people = data;
        renderList();
        if (jump && location.hash === '#mx') { $('#mx').scrollIntoView(); $('#mx').focus({ preventScroll: true }); }
      }
      status.hidden = true;
    } catch (error) {
      if (mine !== turn) return;
      const gone = uid && / 404$/.test(error.message);
      status.hidden = false;
      status.textContent = tr(gone ? 'people.gone' : 'people.error');
      if (gone) box.innerHTML = `<a class="people-back" href="#people">← ${tr('people.title')}</a>`;
      retry.hidden = !!gone;
    }
  }

  retry.addEventListener('click', () => load());
  window.addEventListener('defter:lang', () => {
    if (people) renderList();
    if (matches) renderMatches();
    if (person && !box.hidden) renderPerson();
  });
  return load;
})();
