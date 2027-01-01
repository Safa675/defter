'use strict';

const loadFinances = (() => {
  const status = $('#finances-status'), retry = $('#finances-retry');
  // The owner's book opens with what is due and owed, the company's with what it needs before it exists.
  const LAYOUT = {
    personal: [['due', 'accounts'], ['month', 'later']],
    bilun: [['start', 'month', 'accounts', 'due'], ['later']],
  };
  let request, cache = null;

  const tr = (k, v) => I18N.t(k, v);
  const pick = (o, b) => esc(I18N.pick(o, b));
  const todayIso = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Istanbul' }).format(new Date());
  const day = d => {
    const n = Math.round((toT(d) - toT(todayIso())) / DAY);
    return n < 0 ? fmtD(d) : `${fmtD(d)} · ${n === 0 ? tr('career.today') : n === 1 ? tr('career.tomorrow') : tr('career.in_days', { n })}`;
  };
  const dots = parts => parts.filter(Boolean).join(' · ');

  // Sums arrive as [low, high]. An estimate keeps three digits, so that it doesn't look more exact than it is.
  const span = (range, text) => {
    const [low, high] = range.map(text);
    return low === high ? low : `${low}–${high}`;
  };
  const lira = (range, about) => `${about ? '≈ ' : ''}${span(range, n => I18N.fmtNum(about ? Number(n.toPrecision(3)) : n, 0))} TL`;
  const one = (n, about) => lira([n, n], about);
  const abroad = i => i.currency && i.currency !== 'TRY' && i.amount != null
    ? new Intl.NumberFormat(I18N.locale(), { style: 'currency', currency: i.currency }).format(i.amount) : '';
  const account = a => tr('fin.type.' + a.type, { name: esc(a.name) });
  const label = i => i.type ? account(i) : pick(i, 'name');
  const names = items => items.map(label).join(', ');
  const about = items => items.some(i => i.monthly && i.about);

  const pill = (text, cls = '') => `<span class="proto-pill ${cls}">${text}</span>`;
  const row = (name, sum, { pills = [], small = [], sub = '', extra = '', cls = '' } = {}) => `<li class="${cls}">
      <span class="money-what"><span class="money-name"><strong>${name}</strong>${pills.join('')}</span>${
    small.filter(Boolean).map(s => `<small>${s}</small>`).join('')}</span>
      <span class="money-sum"><strong>${sum}</strong>${sub ? `<small>${sub}</small>` : ''}</span>${extra}</li>`;
  const list = rows => `<ul class="career-list money-list">${rows.join('')}</ul>`;
  const group = (title, sum, rows) => rows.length ? `<h3 class="career-group">${title} <span>${sum}</span></h3>${list(rows)}` : '';
  const section = (title, body) => body ? `<section><h2 class="macro-days-title career-first">${title}</h2>${body}</section>` : '';

  function pills(i, book) {
    return [
      ...(i.state ? [pill(tr('fin.state.' + i.state), i.state === 'won' ? 'st-active' : 'st-planned')] : []),
      ...(i.loan ? [pill(tr('fin.loan'))] : []),
      ...(book === 'bilun' && i.paid_by === 'me' ? [pill(tr('fin.you_pay'), 'st-planned')] : []),
    ];
  }
  const notes = (i, book) => [i.shared ? tr('fin.shared.' + book) : '', pick(i, 'note')];

  const SECTIONS = {
    due: b => section(tr('fin.due'), b.due.length ? list(b.due.map(r => row(label(r), r.lira ? lira(r.lira, r.about) : tr('fin.no_amount'), {
      pills: r.overdue ? [pill(tr('fin.overdue'), 'money-overdue')] : [],
      small: [r.overdue ? tr('fin.since', { date: fmtD(r.date) }) : day(r.date), pick(r, 'note')],
      sub: dots([r.company ? 'Bilun' : '', abroad(r)]),
    }))) : ''),

    accounts: b => section(tr('fin.accounts'), b.accounts.length ? list(b.accounts.map(a => row(account(a), one(a.amount), {
      cls: a.pay && a.due < todayIso() ? 'money-late' : '',
      small: [dots([a.limit ? tr('fin.free', { n: one(Math.max(0, a.limit - a.amount)) }) : '', tr('fin.as_of', { date: fmtD(a.date) })]),
        a.pay ? '' : pick(a, 'note')],
      sub: a.limit ? tr('fin.of', { n: one(a.limit) }) : '',
      extra: a.limit ? `<meter min="0" max="${a.limit}" value="${a.amount}" title="${esc(`${one(a.amount)} ${tr('fin.of', { n: one(a.limit) })}`)}"></meter>` : '',
    }))) : ''),

    month(b, book) {
      const now = i => [i.monthly[0], row(pick(i, 'name'), lira(i.monthly, i.about), {
        pills: pills(i, book), sub: abroad(i),
        small: [i.period === 'month' ? '' : `${lira(i.lira, i.about)} ${tr('fin.per.' + i.period)}`, ...notes(i, book)],
      })];
      const t = b.totals, out = b.costs.filter(i => i.monthly).map(now), missing = b.costs.filter(i => !i.monthly);
      if (t.interest) out.push([t.interest, row(tr('fin.interest'), one(t.interest, true), { small: [tr('fin.interest_note')] })]);
      if (b.company?.monthly[1]) {
        out.push([b.company.monthly[0], row(tr('fin.company'), lira(b.company.monthly, about(b.company.items)),
          { small: [names(b.company.items.filter(i => i.monthly))] })]);
      }
      out.sort((x, y) => y[0] - x[0]);
      return section(tr('fin.month'), group(tr('fin.in'), lira(t.in, about(b.income)), b.income.filter(i => i.monthly).map(i => now(i)[1]))
        + group(tr('fin.out'), lira(t.out, t.about), out.map(o => o[1]))
        + (missing.length ? `<p class="muted money-note">${tr('fin.missing', { names: names(missing) })}</p>` : ''));
    },

    start(b) {
      const s = b.start;
      if (!s) return '';
      const part = sign => i => row(pick(i, 'name'), i.lira ? sign + lira(i.lira, i.about) : tr('fin.no_amount'),
        { small: [i.kept ? tr('fin.kept') : '', pick(i, 'note')], sub: abroad(i) });
      return section(tr('fin.start'), list([...s.needs.map(part('')), ...s.has.map(part('− ')),
        row(tr('fin.k.missing'), lira(s.missing), { cls: 'money-total' })]));
    },

    later(b, book) {
      const plan = i => row(pick(i, 'name'), i.lira ? lira(i.lira, i.about) : tr('fin.no_amount'), {
        pills: pills(i, book), sub: dots([tr('fin.per.' + i.period), abroad(i)]),
        small: [i.date ? day(i.date) : '', ...notes(i, book)],
      });
      const out = b.later_costs.map(plan);
      if (b.company?.missing[1]) {
        out.unshift(row(tr('fin.gap'), lira(b.company.missing), { small: [tr('fin.gap_note')], sub: tr('fin.per.once') }));
      }
      return section(tr(b.start ? 'fin.registered' : 'fin.later'),
        group(tr('fin.in'), '', b.later_income.map(plan)) + group(tr('fin.out'), '', out));
    },
  };

  const tile = (name, value, sub, cls = '') =>
    `<div class="conn-kpi ${cls}"><span class="conn-kpi-label">${name}</span><span class="conn-kpi-val">${value}</span><span class="conn-kpi-sub">${sub}</span></div>`;

  function monthTile(t, missing) {
    if (!t.in[1]) {
      return tile(tr('fin.k.costs'), lira(t.out, t.about), t.mine[1] === t.out[1] && t.out[1] ? tr('fin.mine_all') : t.mine[1] ? tr('fin.mine_some', { n: lira(t.mine, t.about) }) : '');
    }
    const sub = tr(missing ? 'fin.in_out_missing' : 'fin.in_out', { in: lira(t.in), out: lira(t.out, t.about), n: missing });
    return t.left[1] < 0 ? tile(tr('fin.k.short'), lira([-t.left[1], -t.left[0]], t.about), sub) : tile(tr('fin.k.left'), lira(t.left, t.about), sub);
  }

  function tiles(b) {
    const t = b.totals, next = b.later_income.find(i => i.date >= todayIso()), out = [];
    if (b.start) out.push(tile(tr('fin.k.missing'), lira(b.start.missing), tr('fin.k.missing_sub')));
    if (t.owed) out.push(tile(tr('fin.k.owed'), one(t.owed), t.interest ? tr('fin.k.owed_sub', { n: one(t.interest, true) }) : ''));
    if (t.overdue) out.push(tile(tr('fin.overdue'), one(t.overdue), names(b.due.filter(r => r.overdue)), 'money-late'));
    if (b.start && t.money[1]) {
      out.push(tile(tr('fin.k.starts'), lira(t.money), names([...b.later_income.filter(i => i.state === 'won'), ...b.start.needs.filter(i => i.kept)])));
    } else if (t.cash) out.push(tile(tr('fin.k.cash'), one(t.cash), ''));
    if (t.lasts) out.push(tile(tr('fin.k.lasts'), `${span(t.lasts, n => I18N.fmtNum(n, 1))} <small>${tr('fin.months')}</small>`, tr(t.in[1] ? 'fin.k.lasts_net' : 'fin.k.lasts_sub', { n: lira(t.burn, true) })));
    out.push(monthTile(t, b.costs.filter(i => !i.monthly).length));
    if (next) out.push(tile(pick(next, 'name'), fmtD(next.date), dots([day(next.date).split(' · ')[1], next.about ? tr('fin.estimate') : ''])));
    return `<div class="conn-kpis">${out.slice(0, 4).join('')}</div>`;
  }

  // Where the two books still meet; the line goes once neither pays for the other.
  const mixed = b => b.company && (b.company.monthly[1] || b.totals.shared[1]) ? `<p class="money-mixed">${tr('fin.mixed', {
    paid: lira(b.company.monthly, about(b.company.items)), both: lira(b.totals.shared, about(b.costs.filter(i => i.shared))) })}
    <button type="button" class="link" data-open-book="bilun">${tr('fin.open')}</button></p>` : '';

  function foot(b) {
    const used = new Set([...b.costs, ...b.income, ...b.later_costs, ...b.later_income, ...(b.company?.items || [])].map(i => i.currency).filter(c => b.rates[c]));
    const rates = [...used].map(c => `1 ${c} = ${I18N.fmtNum(b.rates[c], 2, 2)} TL`).join(', ');
    return `<p class="muted money-foot">${dots([b.updated ? tr('career.updated', { date: fmtD(b.updated) }) : '', rates ? tr('fin.rate', { rates, date: fmtD(b.rates.date) }) : ''])}</p>`;
  }

  function render() {
    if (!cache) return;
    for (const [book, columns] of Object.entries(LAYOUT)) {
      const b = cache[book], panel = $(`[data-finances-panel="${book}"]`);
      if (b.error) { panel.innerHTML = `<p>${tr('fin.book_error')} <small>${esc(b.error)}</small></p>`; continue; }
      const any = ['accounts', 'income', 'costs', 'later_income', 'later_costs'].some(k => b[k].length) || b.start;
      panel.innerHTML = !any ? `<p class="muted">${tr('fin.empty')}</p>` : `${tiles(b)}
        ${book === 'personal' && cache.bilun.error ? `<p class="money-mixed">${tr('fin.company_error')}</p>` : mixed(b)}
        <div class="money-cols">${columns.map(c => `<div>${c.map(name => SECTIONS[name](b, book)).join('')}</div>`).join('')}</div>${foot(b)}`;
    }
  }

  async function load({ silent = false } = {}) {
    request?.abort();
    const current = request = new AbortController();
    retry.hidden = true;
    if (!cache) { status.hidden = false; status.textContent = tr('fin.loading'); }
    try {
      const data = await api('/api/finances', { signal: current.signal });
      if (current.signal.aborted) return;
      cache = data;
      status.hidden = true;
      render();
    } catch (error) {
      if (current.signal.aborted || (silent && cache)) return;
      status.hidden = false;
      status.textContent = tr('fin.error');
      retry.hidden = false;
    }
  }

  $('#finances').addEventListener('click', event => {
    const button = event.target.closest('[data-open-book]');
    if (button) setFinancesSubtab(button.dataset.openBook);
  });
  retry.addEventListener('click', () => load());
  window.addEventListener('defter:lang', render);
  return load;
})();
