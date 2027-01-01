'use strict';

const loadCareer = (() => {
  const status = $('#career-status'), retry = $('#career-retry');
  let request, cache = null;

  const tr = (k, v) => I18N.t(k, v);
  const pick = (o, b) => I18N.pick(o, b);
  const num = (n, d = 2) => n == null ? '—' : I18N.fmtNum(n, d, d);

  // Ledger dates can be a year, a month or a day.
  const startOf = d => Date.parse(d.length === 4 ? `${d}-01-01` : d.length === 7 ? `${d}-01` : d);
  const endOf = d => {
    if (d.length === 4) return Date.UTC(+d + 1, 0, 1);
    if (d.length === 7) return Date.UTC(+d.slice(0, 4), +d.slice(5, 7), 1);
    return Date.parse(d) + DAY;
  };
  const fmtPart = d => d.length === 4 ? d : d.length === 7 ? `${I18N.months()[+d.slice(5, 7) - 1]} ${d.slice(0, 4)}` : fmtD(d);
  function period(item) {
    if (item.current) return `${fmtPart(item.start)} – ${tr('career.now')}`;
    if (item.start && item.end) return `${fmtPart(item.start)} – ${fmtPart(item.end)}`;
    return fmtPart(item.start || item.end);
  }
  const daysTo = d => Math.round((toT(d) - toT(todayIso())) / DAY);
  const todayIso = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Istanbul' }).format(new Date());
  const inDays = n => n === 0 ? tr('career.today') : n === 1 ? tr('career.tomorrow') : tr('career.in_days', { n });
  const agoDays = n => n === 0 ? tr('career.today') : n === 1 ? tr('career.yesterday') : tr('career.days_ago', { n });

  // Rows that mail or a filed record added say so, and one click takes them back.
  const undoButton = (key, label) => `<button type="button" class="link" data-undo="${esc(key)}">${tr(label)}</button>`;
  const autoMark = (item, label) => item.auto ? `<small class="career-auto">${tr('career.auto')}${
    item.href ? ` · <a href="${esc(item.href)}">${tr('career.note_link')}</a>` : ''} · ${undoButton(item.auto, label)}</small>` : '';

  // ---------------------------------------------------------------- deadlines
  const SHORT = 3;  // on a phone the rest waits behind a button, so open applications stay on the first screen

  function renderDeadlines(items) {
    $('#career-due').innerHTML = items.map(u => `<li>
      <span class="career-when">${u.date ? `<strong>${esc(fmtD(u.date))}</strong><small>${esc(inDays(daysTo(u.date)))}</small>`
        : `<strong>${tr('career.no_date')}</strong>`}</span>
      <span class="career-what"><strong>${esc(pick(u, 'title'))}</strong>${pick(u, 'note') ? `<small>${esc(pick(u, 'note'))}</small>` : ''}${autoMark(u, 'career.remove')}</span>
    </li>`).join('') || `<li class="muted">${tr('career.due_empty')}</li>`;
    const more = $('#career-due-more');
    more.hidden = items.length <= SHORT || $('#career-due').classList.contains('all');
    more.textContent = tr('career.due_more', { n: items.length - SHORT });
  }

  // ---------------------------------------------------------------- applications
  const statusName = a => tr(a.status === 'offer' && a.group === 'program' ? 'career.st.accepted' : 'career.st.' + a.status);

  function appRow(a) {
    const last = a.last_mail;
    // One mail can both open and close an application; removing the row then undoes the status too.
    const ownStatus = a.status_auto && a.status_auto.split(':')[1] !== (a.auto || '').split(':')[1];
    return `<li>
      <div class="career-app-main">
        <strong>${esc(a.company)}</strong>
        ${a.role ? `<span>${esc(a.role)}</span>` : ''}
        ${a.note ? `<small>${esc(a.note)}</small>` : ''}
        ${autoMark(a, 'career.remove')}
      </div>
      <div class="career-app-state">
        <span class="proto-pill app-${esc(a.status)}">${statusName(a)}</span>
        ${ownStatus ? `<small class="career-auto">${tr('career.auto')} · ${undoButton(a.status_auto, 'career.undo')}</small>` : ''}
      </div>
      <div class="career-app-dates">
        <span>${esc(fmtD(a.date))}${a.channel ? ` <small>${esc(a.channel)}</small>` : ''}</span>
        ${last ? `<a href="${esc(last.href)}" title="${esc(last.title)}">${tr('career.last_mail', { date: fmtD(last.date) })}</a>` : ''}
        ${a.open && a.last !== a.date ? `<small>${esc(tr('career.waiting', { when: agoDays(a.days) }))}</small>` : ''}
      </div>
    </li>`;
  }

  const appGroups = apps => ['job', 'program'].map(g => [g, apps.filter(a => a.group === g)]).filter(([, rows]) => rows.length)
    .map(([g, rows]) => `<h3 class="career-group">${tr('career.group.' + g)} <span>${rows.length}</span></h3>
      <ul class="career-list career-apps">${rows.map(appRow).join('')}</ul>`).join('');

  function renderApplications(data) {
    const open = data.applications.filter(a => a.open), closed = data.applications.filter(a => !a.open);
    const rank = { offer: 0, in_process: 1, draft: 2, applied: 3 };
    open.sort((a, b) => rank[a.status] - rank[b.status] || b.last.localeCompare(a.last));
    closed.sort((a, b) => b.last.localeCompare(a.last));
    $('#career-open-meta').textContent = tr('career.count', { n: open.length });
    $('#career-mail-off').hidden = data.mail;
    $('#career-open').innerHTML = appGroups(open) || `<p class="muted">${tr('career.open_empty')}</p>`;
    const totals = new Map();
    for (const a of closed) totals.set(statusName(a), (totals.get(statusName(a)) || 0) + 1);
    $('#career-closed-meta').textContent = [...totals].sort((a, b) => b[1] - a[1]).map(([name, n]) => `${name}: ${n}`).join(' · ');
    $('#career-closed').innerHTML = appGroups(closed);
    $('#career-closed-section').hidden = !closed.length;
    $('#career-undone-section').hidden = !data.undone.length;
    $('#career-undone-title').textContent = tr('career.undone', { n: data.undone.length });
    $('#career-undone').innerHTML = data.undone.map(u => `<li>
      <span class="career-what"><strong>${esc(u.title)}</strong><small>${u.status ? `${tr('career.st.' + u.status)} · ` : ''}${esc(fmtPart(u.date))}</small></span>
      <button type="button" class="link" data-restore="${esc(u.key)}">${tr('career.restore')}</button></li>`).join('');
  }

  // ---------------------------------------------------------------- path
  function renderPath(items) {
    const order = i => i.current ? Infinity : i.end ? endOf(i.end) : startOf(i.start);
    const sorted = [...items].sort((a, b) => order(b) - order(a) || startOf(b.start || b.end) - startOf(a.start || a.end));
    $('#career-path').innerHTML = sorted.map(item => `<li class="lane-${esc(item.lane)}">
      <span class="career-when"><strong>${esc(period(item))}</strong><small class="career-lane"><i></i>${tr('career.lane.' + item.lane)}</small></span>
      <span class="career-what"><strong>${esc(pick(item, 'title'))}</strong>
        ${pick(item, 'org') ? `<span>${esc(pick(item, 'org'))}</span>` : ''}
        ${pick(item, 'detail') ? `<small>${esc(pick(item, 'detail'))}</small>` : ''}${autoMark(item, 'career.remove')}</span>
    </li>`).join('') || `<li class="muted">${tr('career.path_empty')}</li>`;
  }

  // ---------------------------------------------------------------- education
  const termName = id => {
    const [year, season] = id.split('-');
    return `${tr('career.term.' + season)} ${year}`;
  };

  function gpaChart(terms) {
    const pts = terms.filter(t => t.cumulative != null);
    if (pts.length < 2) return '';
    const left = 38, right = 440, top = 14, bottom = 150;
    const x = i => left + 30 + i * (right - left - 60) / (pts.length - 1), y = v => bottom - (bottom - top) * v / 4;
    const grid = [0, 1, 2, 3, 4].map(v => `<line class="macro-grid" x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}"/><text x="${left - 8}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join('');
    const bars = pts.map((t, i) => `<rect class="career-term-bar" x="${x(i) - 12}" y="${y(t.gpa)}" width="24" height="${bottom - y(t.gpa)}" rx="3"><title>${esc(`${termName(t.id)} · ${tr('career.gpa_term')} ${num(t.gpa)}`)}</title></rect>`).join('');
    const line = `<path class="macro-series" d="${pts.map((t, i) => `${i ? 'L' : 'M'}${x(i)} ${y(t.cumulative)}`).join(' ')}"/>`;
    const dots = pts.map((t, i) => `<circle cx="${x(i)}" cy="${y(t.cumulative)}" r="4"><title>${esc(`${termName(t.id)} · ${tr('career.gpa_total')} ${num(t.cumulative)}`)}</title></circle>
      <text class="career-dot-label" x="${x(i) + 16}" y="${y(t.cumulative) - 8}" text-anchor="middle">${num(t.cumulative)}</text>
      <text x="${x(i)}" y="170" text-anchor="middle">${esc(termName(t.id))}</text>`).join('');
    return `<section class="macro-chart career-gpa"><div class="macro-chart-head"><h2>${tr('career.gpa_title')}</h2></div>
      <svg viewBox="0 0 450 178" role="img" aria-label="${tr('career.gpa_title')}">${grid}${bars}${line}${dots}</svg>
      <div class="macro-legend"><span><i class="dot-key"></i>${tr('career.gpa_total')}</span><span><i class="career-term-key"></i>${tr('career.gpa_term')}</span></div></section>`;
  }

  function creditChart(ed) {
    const need = ed.ects_required, left = Math.max(0, need - ed.passed - ed.in_progress);
    const parts = [['passed', ed.passed], ['progress', ed.in_progress], ['left', left]];
    let at = 0;
    const rects = parts.map(([k, v]) => {
      const a = at; at += v;
      return v ? `<rect class="career-ects-${k}" x="${(a / need * 1000 + (a ? 2 : 0)).toFixed(1)}" y="0" width="${Math.max(0, v / need * 1000 - (a ? 2 : 0)).toFixed(1)}" height="20"><title>${esc(`${tr('career.ects.' + k)} · ${v}`)}</title></rect>` : '';
    }).join('');
    return `<section class="macro-chart career-credits"><div class="macro-chart-head"><h2>${tr('career.ects_title', { n: need })}</h2></div>
      <svg class="career-ects" viewBox="0 0 1000 20" preserveAspectRatio="none" role="img" aria-label="${esc(parts.map(([k, v]) => `${tr('career.ects.' + k)} ${v}`).join(', '))}">${rects}</svg>
      <ul class="career-ects-legend">${parts.map(([k, v]) => `<li><i class="career-key-${k}"></i><span>${tr('career.ects.' + k)}</span><strong>${v}</strong></li>`).join('')}</ul>
      <p class="muted">${left ? tr('career.ects_note', { left, retake: ed.retakes.reduce((s, c) => s + c.ects, 0) }) : tr('career.ects_done')}</p></section>`;
  }

  const kpi = (label, value, sub) =>
    `<div class="conn-kpi"><span class="conn-kpi-label">${label}</span><span class="conn-kpi-val">${value}</span><span class="conn-kpi-sub">${sub}</span></div>`;

  function renderEducation(ed) {
    const box = $('#career-education');
    if (!ed) { box.innerHTML = `<p class="muted">${tr('career.edu_empty')}</p>`; return; }
    const latest = ed.terms.findLast(t => t.cumulative != null);
    const reqs = [...(ed.requirements || []).filter(r => r.status !== 'done').map(r => [pick(r, 'title'), pick(r, 'note')]),
      ...(ed.retakes.length ? [[tr('career.retake_title', { n: ed.retakes.length }), ed.retakes.map(c => `${c.code} ${pick(c, 'name')}`).join(', ')]] : [])];
    box.innerHTML = `<div class="conn-kpis">
        ${kpi(tr('career.gpa_total'), `${num(latest?.cumulative)} <small>/ ${num(4)}</small>`, latest ? esc(termName(latest.id)) : '')}
        ${kpi(tr('career.ects.passed'), `${ed.passed} <small>/ ${ed.ects_required}</small>`, tr('career.ects_unit'))}
        ${kpi(tr('career.ects.progress'), ed.in_progress, tr('career.ects_unit'))}
        ${kpi(tr('career.failed'), ed.retakes.reduce((s, c) => s + c.ects, 0), tr('career.failed_sub', { n: ed.retakes.length }))}
      </div>
      <div class="macro-charts">${gpaChart(ed.terms)}${creditChart(ed)}</div>
      ${reqs.length ? `<h2 class="macro-days-title">${tr('career.req_title')}</h2><ul class="career-list">${reqs.map(([t, n]) => `<li><span class="career-what"><strong>${esc(t)}</strong><small>${esc(n)}</small></span></li>`).join('')}</ul>` : ''}
      <div class="macro-section-head"><h2 class="macro-days-title">${tr('career.courses')}</h2><span class="muted">${esc(pick(ed, 'source'))}</span></div>
      ${[...ed.terms].reverse().map((t, i) => `<details class="career-term"${i < 2 ? ' open' : ''}>
        <summary><strong>${esc(termName(t.id))}</strong><span>${t.gpa != null && t.cumulative != null ? `${tr('career.gpa_term')} ${num(t.gpa)} · ` : ''}${t.earned === t.ects || !t.courses.some(c => c.grade) ? tr('career.ects_n', { n: t.ects }) : tr('career.ects_of', { n: t.earned, of: t.ects })}</span></summary>
        <table class="macro-table career-courses"><thead class="career-sr"><tr><th scope="col">${tr('career.course')}</th><th scope="col">${tr('career.ects_unit')}</th><th scope="col">${tr('career.grade')}</th></tr></thead>
        <tbody>${t.courses.map(c => `<tr class="course-${c.state}"><th scope="row"><div><span>${esc(c.code)}</span><span>${esc(pick(c, 'name'))}</span></div></th><td>${c.ects}</td><td>${c.grade ? esc(c.grade) : tr('career.taking')}</td></tr>`).join('')}</tbody></table>
      </details>`).join('')}`;
  }

  function render() {
    if (!cache) return;
    const updated = $('#career-updated');
    updated.hidden = !cache.updated;
    if (cache.updated) updated.textContent = tr('career.updated', { date: fmtD(cache.updated) });
    renderDeadlines(cache.upcoming);
    renderApplications(cache);
    renderPath(cache.path);
    renderEducation(cache.education);
  }

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = true;
    if (!cache) { status.hidden = false; status.textContent = tr('career.loading'); }
    try {
      const data = await api('/api/career', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      const any = data.path.length || data.applications.length || data.upcoming.length || data.undone.length || data.education;
      status.hidden = !!any;
      if (!any) status.textContent = tr('career.empty');
      $('#career-body').hidden = !any;
      render();
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('career.error');
      retry.hidden = false;
    }
  }

  const done = $('#career-done');

  async function setUndone(button, key, undone) {
    button.disabled = true;
    try {
      await post('/api/career/undo', { key, undone });
      await load();
      done.textContent = tr(undone ? 'career.undo_done' : 'career.restore_done');
    } catch (error) {
      button.disabled = false;
      done.textContent = tr('career.undo_error');
    }
    done.hidden = false;
    done.focus({ preventScroll: true });  // the button that was clicked is gone; the message sticks to the top
  }

  $('#career-body').addEventListener('click', event => {
    const button = event.target.closest('[data-undo], [data-restore]');
    if (button) setUndone(button, button.dataset.undo || button.dataset.restore, 'undo' in button.dataset);
  });
  $('#career-due-more').addEventListener('click', event => {
    $('#career-due').classList.add('all');
    event.currentTarget.hidden = true;
  });
  for (const tab of document.querySelectorAll('[data-career-subtab]')) tab.addEventListener('click', () => { done.hidden = true; });
  retry.addEventListener('click', load);
  window.addEventListener('defter:lang', () => { done.hidden = true; render(); });
  return load;
})();
