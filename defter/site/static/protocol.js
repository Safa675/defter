'use strict';

const loadProtocol = (() => {
  const status = $('#protocol-status'), retry = $('#protocol-retry'), content = $('#protocol-content');
  let request, cache = null;

  const tr = (k, v) => I18N.t(k, v);
  const pick = (o, b) => I18N.pick(o, b);
  const pill = (st, prefix = 'proto.st.') =>
    `<span class="proto-pill st-${esc(st || 'pending')}">${esc(tr(prefix + (st || 'pending')))}</span>`;

  function render() {
    if (!cache) return;
    const parts = [];

    if (cache.phase) {
      parts.push(`<article class="fitness-card proto-phase-card">
        <div class="fitness-panel-head">
          <h2>${esc(pick(cache.phase, 'title'))}</h2>
          ${cache.updated ? `<span class="muted">${tr('proto.updated', { date: fmtD(cache.updated) })}</span>` : ''}
        </div>
        <p class="muted proto-phase-detail">${esc(pick(cache.phase, 'detail'))}</p>
      </article>`);
    }

    const daily = cache.daily_active || [];
    if (daily.length) {
      parts.push(`<section class="proto-block">
        <h2 class="macro-days-title">${tr('proto.daily_title')}</h2>
        <div class="macro-table-wrap"><table class="macro-table proto-table">
          <thead><tr>
            <th scope="col">${tr('proto.col.compound')}</th>
            <th scope="col">${tr('proto.col.dose')}</th>
            <th scope="col">${tr('proto.col.schedule')}</th>
            <th scope="col">${tr('proto.col.lab_link')}</th>
          </tr></thead>
          <tbody>${daily.map(d => `<tr>
            <th scope="row">
              <div class="proto-name-row">
                <strong>${esc(d.name)}</strong>
                <span class="proto-pill cat-${esc(d.category || 'supp')}">${esc(tr('proto.cat.' + (d.category || 'supp')))}</span>
              </div>
              <small class="muted">${esc(pick(d, 'purpose'))}</small>
            </th>
            <td><strong>${esc(d.dose)}</strong>${d.started ? `<br><small class="muted">${esc(d.started)}</small>` : ''}</td>
            <td class="text-left">${esc(pick(d, 'schedule'))}</td>
            <td class="text-left"><span class="proto-lab-tag">${esc(d.lab_link || '—')}</span></td>
          </tr>`).join('')}</tbody>
        </table></div>
      </section>`);
    }

    const cycle = cache.cycle_compounds || [];
    if (cycle.length) {
      parts.push(`<section class="proto-block">
        <h2 class="macro-days-title">${tr('proto.cycle_title')}</h2>
        <div class="macro-table-wrap"><table class="macro-table proto-table">
          <thead><tr>
            <th scope="col">${tr('proto.col.role')}</th>
            <th scope="col">${tr('proto.col.compound')}</th>
            <th scope="col">${tr('proto.col.status')}</th>
            <th scope="col">${tr('proto.col.dose')}</th>
            <th scope="col">${tr('proto.col.schedule')}</th>
          </tr></thead>
          <tbody>${cycle.map(c => `<tr>
            <th scope="row">${esc(pick(c, 'role'))}</th>
            <td class="text-left"><strong>${esc(c.name)}</strong><br><small class="muted">${esc(pick(c, 'notes'))}</small></td>
            <td>${pill(c.status)}</td>
            <td>${esc(c.dose)}</td>
            <td class="text-left">${esc(pick(c, 'schedule'))}</td>
          </tr>`).join('')}</tbody>
        </table></div>
      </section>`);
    }

    const inv = cache.inventory || [];
    if (inv.length) {
      parts.push(`<section class="proto-block">
        <h2 class="macro-days-title">${tr('proto.inventory_title')}</h2>
        <div class="macro-table-wrap"><table class="macro-table proto-table">
          <thead><tr>
            <th scope="col">${tr('proto.col.item')}</th>
            <th scope="col">${tr('proto.col.status')}</th>
            <th scope="col">${tr('proto.col.qty')}</th>
            <th scope="col">${tr('proto.col.source')}</th>
            <th scope="col">${tr('body.col.note')}</th>
          </tr></thead>
          <tbody>${inv.map(i => `<tr>
            <th scope="row">${esc(i.item)}</th>
            <td>${pill(i.status)}</td>
            <td>${esc(i.qty || '—')}</td>
            <td class="text-left">${esc(i.source || '—')}</td>
            <td class="text-left muted">${esc(pick(i, 'note'))}</td>
          </tr>`).join('')}</tbody>
        </table></div>
      </section>`);
    }

    const reactive = cache.reactive_ancillaries || [];
    if (reactive.length) {
      parts.push(`<section class="proto-block">
        <h2 class="macro-days-title">${tr('proto.reactive_title')}</h2>
        <div class="macro-table-wrap"><table class="macro-table proto-table">
          <thead><tr>
            <th scope="col">${tr('proto.col.trigger')}</th>
            <th scope="col">${tr('proto.col.compound')}</th>
            <th scope="col">${tr('proto.col.dose')}</th>
            <th scope="col">${tr('proto.col.rule')}</th>
          </tr></thead>
          <tbody>${reactive.map(r => `<tr>
            <th scope="row">${esc(pick(r, 'trigger'))}</th>
            <td class="text-left"><strong>${esc(r.compound)}</strong></td>
            <td class="text-left">${esc(r.dose)}</td>
            <td class="text-left muted">${esc(pick(r, 'rule'))}</td>
          </tr>`).join('')}</tbody>
        </table></div>
      </section>`);
    }

    const excl = cache.hard_exclusions || [];
    if (excl.length) {
      parts.push(`<section class="proto-block proto-exclusions">
        <h3>${tr('proto.exclusions_title')}</h3>
        <ul>${excl.map(x => `<li>${esc(pick(x))}</li>`).join('')}</ul>
      </section>`);
    }

    content.innerHTML = parts.join('');
  }

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = true;
    if (!cache) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = tr('proto.loading');
    }
    try {
      const data = await api('/api/protocol', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      const hasAny = data.phase || data.daily_active?.length || data.cycle_compounds?.length || data.inventory?.length;
      if (!hasAny) {
        content.hidden = true;
        status.hidden = false;
        status.textContent = tr('proto.empty');
        return;
      }
      render();
      content.hidden = false;
      status.hidden = true;
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('proto.error');
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', () => load());
  window.addEventListener('defter:lang', () => { if (cache) render(); });
  return load;
})();
