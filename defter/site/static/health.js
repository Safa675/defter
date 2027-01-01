'use strict';

const loadHealth = (() => {
  const status = $('#health-status'), retry = $('#health-retry'), content = $('#health-content');
  const clinicalSection = $('#health-clinical');
  const watchSection = $('#health-watch-section'), vaccinesSection = $('#health-vaccines-section');
  const KEY_TRENDS = [
    ['cbc_iron', 'Ferritin'],
    ['cbc_iron', 'HCT'],
    ['metabolic_kidney', 'Uric Acid'],
    ['lipids', 'HDL'],
    ['lipids', 'LDL'],
    ['thyroid', 'TSH'],
  ];
  let request, cache = null, activePanel = 'all', activeCondFilter = 'all', expandedMarkers = new Set();

  const tr = (k, v) => I18N.t(k, v);
  const pick = (o, b) => I18N.pick(o, b);
  const fmtN = (n, d = 2) => n == null ? '—' : I18N.fmtNum(n, d);
  const pdfLink = name => name
    ? `<a class="health-pdf-link" href="/api/health/file?name=${encodeURIComponent(name)}" target="_blank" rel="noreferrer">${tr('health.view_pdf')}</a>`
    : `<span class="muted">${tr('health.no_pdf')}</span>`;

  function refText(p) {
    if (p.ref_low != null && p.ref_high != null) return `${fmtN(p.ref_low)}–${fmtN(p.ref_high)}`;
    if (p.ref_low != null) return `≥ ${fmtN(p.ref_low)}`;
    if (p.ref_high != null) return `≤ ${fmtN(p.ref_high)}`;
    return '—';
  }

  function normFlag(flag) {
    return String(flag || '').trim().toUpperCase();
  }

  function pointFlag(p) {
    const f = normFlag(p && p.flag);
    if (f) return f;
    if (p && p.num != null) {
      if (p.ref_high != null && p.num > p.ref_high) return 'H';
      if (p.ref_low != null && p.num < p.ref_low) return 'L';
    }
    return '';
  }

  function flagBadge(flag) {
    const f = normFlag(flag);
    if (!f) return '';
    const cls = f === 'H' || f === 'POS' ? 'flag-high' : 'flag-low';
    return `<span class="health-flag ${cls}">${esc(f)}</span>`;
  }

  function signedDelta(delta, unit) {
    if (delta == null) return '<span class="muted">—</span>';
    if (Math.abs(delta) < 0.005) return '<span class="muted">0</span>';
    const sign = delta > 0 ? '+' : '−';
    return `${sign}${fmtN(Math.abs(delta), 2)}${unit ? ' ' + esc(unit) : ''}`;
  }

  function sparkline(points) {
    const pts = points.filter(p => p.num != null);
    if (pts.length < 2) return `<span class="muted">${pts.length}×</span>`;
    const vals = pts.map(p => p.num);
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const t0 = toT(pts[0].date), t1 = toT(pts.at(-1).date);
    const x = p => t0 === t1 ? 50 : 4 + 92 * (toT(p.date) - t0) / (t1 - t0);
    const y = p => hi === lo ? 10 : 17 - 14 * (p.num - lo) / (hi - lo);
    const poly = pts.map(p => `${x(p).toFixed(1)},${y(p).toFixed(1)}`).join(' ');
    const dots = pts.map(p => {
      const fl = pointFlag(p);
      return `<circle cx="${x(p).toFixed(1)}" cy="${y(p).toFixed(1)}" r="${fl ? 2.5 : 1.7}" class="${fl ? 'spark-flag' : ''}"><title>${esc(fmtD(p.date) + ' · ' + p.value + (p.unit ? ' ' + p.unit : ''))}</title></circle>`;
    }).join('');
    return `<svg class="health-spark" viewBox="0 0 100 20" aria-hidden="true"><polyline points="${poly}"/>${dots}</svg>`;
  }

  function trendChart(m) {
    const pts = m.points.filter(p => p.num != null);
    if (pts.length < 2) return '';
    const latest = m.latest;
    const refLow = latest.ref_low, refHigh = latest.ref_high;
    const nums = pts.map(p => p.num);
    if (refLow != null) nums.push(refLow);
    if (refHigh != null) nums.push(refHigh);
    const rawMin = Math.min(...nums), rawMax = Math.max(...nums);
    const span = Math.max(rawMax - rawMin, Math.abs(rawMax) * 0.15, 0.5);
    const min = Math.max(0, rawMin - span * 0.18);
    const max = rawMax + span * 0.18;
    const mid = (min + max) / 2;
    const left = 44, right = 454, top = 12, bottom = 118;
    const t0 = toT(pts[0].date), t1 = toT(pts.at(-1).date);
    const x = t => t0 === t1 ? (left + right) / 2 : left + (t - t0) / (t1 - t0) * (right - left);
    const y = v => bottom - (bottom - top) * (v - min) / ((max - min) || 1);
    const grid = [min, mid, max].map(v => `<line class="macro-grid" x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}"/>
      <text x="${left - 7}" y="${y(v) + 4}" text-anchor="end">${fmtN(v, max < 10 ? 1 : 0)}</text>`).join('');
    let band = '';
    if (refLow != null && refHigh != null) {
      const yTop = y(Math.min(max, refHigh)), yBot = y(Math.max(min, refLow));
      band = `<rect class="macro-band" x="${left}" y="${yTop}" width="${right - left}" height="${Math.max(1, yBot - yTop)}"/>`;
    } else if (refLow != null) {
      band = `<line class="macro-maintenance" x1="${left}" x2="${right}" y1="${y(refLow)}" y2="${y(refLow)}"/>`;
    } else if (refHigh != null) {
      band = `<line class="macro-maintenance" x1="${left}" x2="${right}" y1="${y(refHigh)}" y2="${y(refHigh)}"/>`;
    }
    const path = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(toT(p.date)).toFixed(1)} ${y(p.num).toFixed(1)}`).join(' ');
    const dots = pts.map(p => {
      const fl = pointFlag(p);
      return `<circle class="${fl ? 'health-dot-flag' : ''}" cx="${x(toT(p.date)).toFixed(1)}" cy="${y(p.num).toFixed(1)}" r="${fl ? 3.8 : 3}"><title>${esc(fmtD(p.date) + ' · ' + p.value + (m.unit ? ' ' + m.unit : '') + (fl ? ' (' + fl + ')' : ''))}</title></circle>`;
    }).join('');
    const latestFlag = pointFlag(latest);
    const labels = `<text x="${left}" y="138" text-anchor="start">${esc(pts[0].date.slice(0, 7))}</text>
      <text x="${right}" y="138" text-anchor="end">${esc(pts.at(-1).date.slice(0, 7))}</text>`;
    return `<section class="macro-chart health-trend-card${latestFlag ? ' health-trend-flagged' : ''}">
      <div class="macro-chart-head">
        <h2>${esc(m.marker)}</h2>
        <span>${fmtD(latest.date)} <strong${latestFlag ? ' class="health-val-flag"' : ''}>${esc(latest.value)}${m.unit ? ' ' + esc(m.unit) : ''}</strong> ${flagBadge(latestFlag)}</span>
      </div>
      <svg viewBox="0 0 470 146" role="img" aria-label="${esc(m.marker)}">
        ${grid}${band}<path class="macro-series" d="${path}"/>${dots}${labels}
      </svg>
      <div class="macro-legend">
        <span><i class="band-key"></i>${tr('health.col.ref')} ${esc(refText(latest))}${m.unit ? ' ' + esc(m.unit) : ''}</span>
        <span>${pts.length}×</span>
      </div>
    </section>`;
  }

  function renderConditions(data) {
    const el = $('#health-conditions-block');
    const meta = $('#health-cond-meta');
    const items = data.conditions || [];
    if (!items.length) {
      meta.textContent = '';
      el.innerHTML = `<p class="muted">${tr('health.cond_empty')}</p>`;
      return;
    }
    const counts = {
      all: items.length,
      active: items.filter(c => c.status === 'active').length,
      watch: items.filter(c => c.status === 'watch').length,
      resolved: items.filter(c => c.status === 'resolved').length,
    };
    meta.textContent = tr('health.cond_summary', { active: counts.active, watch: counts.watch, resolved: counts.resolved });
    const filters = ['all', 'active', 'watch', 'resolved'].filter(k => k === 'all' || counts[k] > 0);
    const pills = `<div class="health-pills" role="group" aria-label="${esc(tr('health.cond_title'))}">
      ${filters.map(k => `<button type="button" data-cond-filter="${k}" class="${activeCondFilter === k ? 'on' : ''}">${esc(tr('health.cond_filter.' + k))} <small>${counts[k]}</small></button>`).join('')}
    </div>`;
    const shown = activeCondFilter === 'all' ? items : items.filter(c => c.status === activeCondFilter);
    const cards = shown.map(c => {
      const st = c.status || 'active';
      const cat = c.category || 'other';
      const action = pick(c, 'action');
      return `<article class="health-cond-card st-${esc(st)}">
        <header>
          <div class="health-img-head">
            <strong>${esc(pick(c, 'name'))}</strong>
            ${c.icd10 ? `<span class="health-icd-pill">${esc(c.icd10)}</span>` : ''}
          </div>
          <div class="health-img-meta">
            <span class="health-mod-pill">${esc(tr('health.cond_cat.' + cat))}</span>
            <span class="proto-pill cond-${esc(st)}">${esc(tr('health.cond_status.' + st))}</span>
          </div>
        </header>
        ${c.since ? `<p class="muted health-img-fac">${tr('health.cond_since', { date: esc(c.since) })}</p>` : ''}
        <p class="health-img-desc">${esc(pick(c, 'summary'))}</p>
        ${action ? `<p class="health-cond-action"><span>${tr('health.cond_next')}:</span> ${esc(action)}</p>` : ''}
      </article>`;
    }).join('');
    el.innerHTML = `${pills}<div class="health-cond-grid">${cards}</div>`;
  }

  function renderWatch(data) {
    const el = $('#health-watch-block');
    const items = data.watch_items || [];
    el.hidden = !items.length;
    watchSection.hidden = !items.length;
    if (!items.length) return;
    el.innerHTML = `<div class="macro-section-head">
        <h2 class="macro-days-title">${tr('health.watch_title')}</h2>
      </div>
      <div class="health-watch-grid">${items.map(w => `<article class="health-watch-card sev-${esc(w.severity || 'info')}">
        <strong>${esc(pick(w, 'title'))}</strong>
        <p>${esc(pick(w, 'detail'))}</p>
      </article>`).join('')}</div>`;
  }

  function renderTrends(data) {
    const el = $('#health-trends-block');
    const lookup = new Map();
    for (const p of data.panels || []) {
      for (const m of p.markers) lookup.set(`${p.id}:${m.marker}`, m);
    }
    const charts = KEY_TRENDS.map(([pid, name]) => lookup.get(`${pid}:${name}`)).filter(Boolean).map(trendChart).filter(Boolean);
    el.hidden = !charts.length;
    if (!charts.length) return;
    el.innerHTML = `<h3 class="health-subhead">${tr('health.key_trends')}</h3>
      <div class="macro-charts health-trend-grid">${charts.join('')}</div>`;
  }

  function renderPanels(data) {
    const el = $('#health-panels-block');
    const panels = data.panels || [];
    if (!panels.length) { el.innerHTML = ''; return; }
    const flaggedCount = panels.reduce((n, p) => n + p.markers.filter(m => Boolean(pointFlag(m.latest))).length, 0);
    if (activePanel === 'flagged' && flaggedCount === 0) activePanel = 'all';
    const pills = `<div class="health-pills" role="group" aria-label="Lab panels">
      <button type="button" data-lab-panel="all" class="${activePanel === 'all' ? 'on' : ''}">${tr('health.all_panels')}</button>
      ${flaggedCount ? `<button type="button" data-lab-panel="flagged" class="health-pill-flagged${activePanel === 'flagged' ? ' on' : ''}">${tr('health.flagged_only')} <small>${flaggedCount}</small></button>` : ''}
      ${panels.map(p => `<button type="button" data-lab-panel="${esc(p.id)}" class="${activePanel === p.id ? 'on' : ''}">${esc(tr('health.panel.' + p.id))} <small>${p.markers.length}</small></button>`).join('')}
    </div>`;

    const shown = activePanel === 'flagged'
      ? panels.map(p => ({ ...p, markers: p.markers.filter(m => Boolean(pointFlag(m.latest))) })).filter(p => p.markers.length)
      : (activePanel === 'all' ? panels : panels.filter(p => p.id === activePanel));
    const tables = shown.map(p => {
      const rows = p.markers.map(m => {
        const id = `${p.id}:${m.marker}`;
        const open = expandedMarkers.has(id);
        const l = m.latest;
        const fl = pointFlag(l);
        const mainRow = `<tr class="health-marker-row${fl ? ' health-row-flagged' : ''}${open ? ' open' : ''}" data-marker-id="${esc(id)}">
          <th scope="row">${esc(m.marker)}${m.unit ? ` <small class="muted">${esc(m.unit)}</small>` : ''}</th>
          <td><strong${fl ? ' class="health-val-flag"' : ''}>${esc(l.value)}</strong> ${flagBadge(fl)}<br><small class="muted">${fmtD(l.date)}</small></td>
          <td>${esc(refText(l))}</td>
          <td>${signedDelta(m.delta, '')}</td>
          <td class="health-spark-cell">${sparkline(m.points)}</td>
        </tr>`;
        if (!open) return mainRow;
        const histRows = m.points.slice().reverse().map(pt => {
          const pfl = pointFlag(pt);
          return `<tr${pfl ? ' class="health-row-flagged"' : ''}>
          <td>${fmtD(pt.date)}</td>
          <td><strong${pfl ? ' class="health-val-flag"' : ''}>${esc(pt.value)}</strong>${pt.unit ? ' ' + esc(pt.unit) : ''} ${flagBadge(pfl)}</td>
          <td>${esc(refText(pt))}</td>
          <td>${esc(pt.facility || '—')}</td>
          <td>${esc(pt.note || '—')}</td>
          <td>${pdfLink(pt.pdf)}</td>
        </tr>`;
        }).join('');
        return mainRow + `<tr class="health-marker-detail"><td colspan="5">
          <div class="health-hist-box">
            <table class="health-hist-table">
              <thead><tr>
                <th>${tr('health.col.date')}</th><th>${tr('health.col.latest')}</th><th>${tr('health.col.ref')}</th>
                <th>${tr('health.col.facility')}</th><th>${tr('body.col.note')}</th><th>${tr('health.col.pdf')}</th>
              </tr></thead>
              <tbody>${histRows}</tbody>
            </table>
          </div>
        </td></tr>`;
      }).join('');
      return `<section class="health-panel-group">
        <h3 class="health-subhead">${esc(tr('health.panel.' + p.id))}</h3>
        <div class="macro-table-wrap"><table class="macro-table health-table">
          <thead><tr>
            <th scope="col">${tr('health.col.marker')}</th>
            <th scope="col">${tr('health.col.latest')}</th>
            <th scope="col">${tr('health.col.ref')}</th>
            <th scope="col">${tr('health.col.delta')}</th>
            <th scope="col">${tr('health.col.trend')}</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </section>`;
    }).join('');

    el.innerHTML = `${pills}<p class="muted health-hint">${tr('health.click_marker_hint')}</p>${tables}`;
  }

  function renderDraws(data) {
    const el = $('#health-draws-block');
    const draws = data.draws || [];
    el.hidden = !draws.length;
    if (!draws.length) return;
    el.innerHTML = `<details class="macro-body-history">
      <summary>${tr('health.draws_history', { n: draws.length })}</summary>
      <div class="macro-table-wrap"><table class="macro-table health-draws-table">
        <thead><tr>
          <th scope="col">${tr('health.col.date')}</th>
          <th scope="col">${tr('health.col.facility')}</th>
          <th scope="col">${tr('health.col.tests')}</th>
          <th scope="col">${tr('health.col.pdf')}</th>
        </tr></thead>
        <tbody>${draws.map(d => `<tr>
          <th scope="row">${fmtD(d.date)}</th>
          <td class="text-left">${esc(d.facility || '—')}</td>
          <td>${d.count}${d.flagged ? ` <span class="health-flag flag-high">${tr('health.flagged_n', { n: d.flagged })}</span>` : ''}</td>
          <td>${pdfLink(d.pdf)}</td>
        </tr>`).join('')}</tbody>
      </table></div>
    </details>`;
  }

  function renderChecklist(data) {
    const el = $('#health-checklist-block');
    const list = data.cycle_lab_checklist || [];
    el.hidden = !list.length;
    if (!list.length) return;
    el.innerHTML = `<details class="macro-body-history">
      <summary>${tr('health.checklist_title')}</summary>
      <div class="health-checklist">${list.map(c => `<article class="health-check-card st-${esc(c.status || 'upcoming')}">
        <header>
          <strong>${esc(c.stage)} · ${esc(pick(c, 'title'))}</strong>
          <span class="proto-pill st-${esc(c.status || 'upcoming')}">${esc(tr('health.checklist.' + (c.status || 'upcoming')))}</span>
        </header>
        <p class="muted">${esc(pick(c, 'timing'))}</p>
        <p class="health-check-tests">${esc(c.tests)}</p>
        <p class="muted">${esc(pick(c, 'goal'))}</p>
      </article>`).join('')}</div>
    </details>`;
  }

  function renderClinical(data) {
    const sperms = data.spermiograms || [];
    const imaging = data.imaging || [];
    const vaccines = data.vaccines || [];
    clinicalSection.hidden = !sperms.length && !imaging.length;

    const spermEl = $('#health-sperm-block');
    spermEl.hidden = !sperms.length;
    if (sperms.length) {
      spermEl.innerHTML = `<div class="macro-section-head">
        <h2 class="macro-days-title">${tr('health.sperm_title')}</h2>
      </div>` + sperms.map(s => `<article class="fitness-card health-sperm-card">
        <div class="fitness-panel-head">
          <h3>${fmtD(s.date)} · ${esc(s.facility || '')}</h3>
          <span class="muted">${esc(s.method || '')}${s.abstinence_days ? ' · ' + tr('health.sperm_abstinence', { n: s.abstinence_days }) : ''}</span>
        </div>
        <p class="health-clinical-summary">${esc(pick(s.summary))}</p>
        <div class="macro-table-wrap"><table class="macro-table health-table">
          <thead><tr>
            <th scope="col">${tr('health.col.marker')}</th>
            <th scope="col">${tr('health.col.latest')}</th>
            <th scope="col">${tr('health.col.ref')}</th>
            <th scope="col">${tr('body.col.note')}</th>
          </tr></thead>
          <tbody>${(s.metrics || []).map(m => {
            const fl = normFlag(m.flag);
            return `<tr${fl ? ' class="health-row-flagged"' : ''}>
            <th scope="row">${esc(pick(m, 'name'))}</th>
            <td><strong${fl ? ' class="health-val-flag"' : ''}>${esc(m.value)}${m.unit ? ' ' + esc(m.unit) : ''}</strong> ${flagBadge(fl)}</td>
            <td>${esc(m.ref || '—')}</td>
            <td class="text-left muted">${esc(m.note || '—')}</td>
          </tr>`;
          }).join('')}</tbody>
        </table></div>
      </article>`).join('');
    }

    const imgEl = $('#health-imaging-block');
    imgEl.hidden = !imaging.length;
    if (imaging.length) {
      imgEl.innerHTML = `<div class="macro-section-head">
        <h2 class="macro-days-title">${tr('health.imaging_title', { n: imaging.length })}</h2>
      </div>
      <div class="health-imaging-list">${imaging.map(img => `<article class="health-img-card">
        <header>
          <div class="health-img-head">
            <span class="health-mod-pill">${esc(img.modality)}</span>
            <strong>${esc(pick(img, 'title'))}</strong>
          </div>
          <div class="health-img-meta">
            <span class="muted">${fmtD(img.date)}</span>
            <span class="proto-pill img-${esc(img.status || 'normal')}">${esc(tr('health.imaging_status.' + (img.status || 'normal')))}</span>
            ${img.pdf ? pdfLink(img.pdf) : ''}
          </div>
        </header>
        <p class="muted health-img-fac">${esc(img.facility || '')}</p>
        <p class="health-img-desc">${esc(pick(img, 'summary'))}</p>
      </article>`).join('')}</div>`;
    }

    const vaxEl = $('#health-vaccines-block');
    vaxEl.hidden = !vaccines.length;
    vaccinesSection.hidden = !vaccines.length;
    if (vaccines.length) {
      vaxEl.innerHTML = `<div class="macro-section-head">
        <h2 class="macro-days-title">${tr('health.vaccines_title')}</h2>
      </div>
      <div class="health-watch-grid">${vaccines.map(v => `<article class="health-watch-card vax-${esc(v.status || 'done')}">
        <div class="health-vax-head">
          <strong>${esc(pick(v, 'name'))}</strong>
          <span class="proto-pill vax-${esc(v.status || 'done')}">${esc(tr('health.vax.' + (v.status || 'done')))}</span>
        </div>
        <p class="muted">${fmtD(v.last_date)}</p>
        <p>${esc(pick(v, 'detail'))}</p>
      </article>`).join('')}</div>`;
    }
  }

  function render() {
    if (!cache) return;
    const upd = $('#health-updated');
    if (upd) {
      upd.hidden = !cache.updated;
      upd.textContent = cache.updated ? tr('proto.updated', { date: fmtD(cache.updated) }) : '';
    }
    const draws = cache.draws || [];
    const meta = $('#health-labs-meta');
    if (draws.length) {
      meta.textContent = tr('health.draws_count', {
        n: draws.length,
        first: draws.at(-1).date.slice(0, 4),
        last: fmtD(draws[0].date),
      });
    } else {
      meta.textContent = '';
    }
    renderConditions(cache);
    renderWatch(cache);
    renderTrends(cache);
    renderPanels(cache);
    renderDraws(cache);
    renderChecklist(cache);
    renderClinical(cache);
  }

  $('#health-conditions-block').addEventListener('click', event => {
    const pill = event.target.closest('[data-cond-filter]');
    if (!pill || !cache) return;
    activeCondFilter = pill.dataset.condFilter;
    renderConditions(cache);
  });

  $('#health-panels-block').addEventListener('click', event => {
    const pill = event.target.closest('[data-lab-panel]');
    if (pill) {
      activePanel = pill.dataset.labPanel;
      renderPanels(cache);
      return;
    }
    const row = event.target.closest('tr[data-marker-id]');
    if (row && !event.target.closest('a')) {
      const id = row.dataset.markerId;
      if (expandedMarkers.has(id)) expandedMarkers.delete(id);
      else expandedMarkers.add(id);
      renderPanels(cache);
    }
  });

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = true;
    if (!cache) {
      content.hidden = clinicalSection.hidden = watchSection.hidden = vaccinesSection.hidden = true;
      status.hidden = false;
      status.textContent = tr('health.loading');
    }
    try {
      const data = await api('/api/health', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      const hasAny = (data.draws?.length || 0) + (data.conditions?.length || 0) + (data.spermiograms?.length || 0) + (data.imaging?.length || 0) > 0;
      if (!hasAny) {
        status.hidden = false;
        status.textContent = tr('health.empty');
        return;
      }
      render();
      content.hidden = false;
      status.hidden = true;
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('health.error');
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', () => load());
  window.addEventListener('defter:lang', () => { if (cache) render(); });
  return load;
})();
