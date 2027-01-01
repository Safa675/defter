'use strict';
/* Timeline additions: arcs to what followed within 90 minutes, hatching before a source begins, the overview bar.
   Loads before app.js, whose first paint may come early: S, ctx, xOf, api … are read only when a function runs. */
const TimelineExtras = (() => {
  const CHAIN_MS = 90 * 60e3, CHAIN_MAX = 5;
  const tr = (key, vars) => I18N.t(key, vars);

  // ---------------------------------------------------------------- 90-minute arcs (hour mode only)
  const blockKey = b => `${b.lane}|${b.eid ?? b.t0}`;
  let memo = {};

  /* Up to five entries, in any lane, that began within 90 minutes after this block's first entry. All-day entries
     have no moment to measure from; free and read-only calendar entries are not something the owner did. */
  function chain(from) {
    if (!from || from.allday || !S.hours) return [];
    if (memo.hours !== S.hours || memo.from !== from) {
      const next = S.hours.blocks
        .filter(b => !b.allday && (b.avail || 'busy') === 'busy' && b.at > from.at && b.at - from.at <= CHAIN_MS)
        .sort((a, b) => a.at - b.at).slice(0, CHAIN_MAX)
        .map(b => ({ block: b, minutes: Math.round((b.at - from.at) / 60e3) }));
      memo = { hours: S.hours, from, next };
    }
    return memo.next;
  }

  function activeBlock() {
    if (S.hourHover) return S.hourHover;
    return S.chainLock && S.hours ? S.hours.blocks.find(b => blockKey(b) === S.chainLock) : null;
  }

  function toggleLock(block) {
    const key = block && blockKey(block);
    S.chainLock = key === S.chainLock ? null : key;
    return !!S.chainLock;
  }

  function paintChain(sm, laneIdx) {
    const from = activeBlock();
    if (!from || laneIdx[from.lane] == null) return;
    const mid = lane => sm.topY + laneIdx[lane] * sm.pitch + sm.laneH / 2;
    const next = chain(from).filter(n => laneIdx[n.block.lane] != null);
    const x0 = xOf(from.at), y0 = mid(from.lane);
    const arcs = next.map(({ block }) => {
      const x1 = xOf(block.at), y1 = mid(block.lane);
      return { x1, y1, top: Math.min(y0, y1) - 12 - Math.min(34, (x1 - x0) * 0.45), color: S.colors[sm.lanes[laneIdx[block.lane]].color] };
    });
    const stroke = a => { ctx.beginPath(); ctx.moveTo(x0, y0); ctx.bezierCurveTo(x0, a.top, a.x1, a.top, a.x1, a.y1); ctx.stroke(); };
    ctx.strokeStyle = S.colors.bg; ctx.lineWidth = 4.5;
    arcs.forEach(stroke);
    ctx.lineWidth = 1.8;
    for (const a of arcs) { ctx.strokeStyle = a.color; stroke(a); }
    ctx.strokeStyle = S.colors.bg; ctx.lineWidth = 1.5;
    for (const a of [...arcs, { x1: x0, y1: y0, color: S.colors.text }]) {
      ctx.fillStyle = a.color;
      ctx.beginPath(); ctx.arc(a.x1, a.y1, 3.6, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    }
  }

  function chainHtml(from) {
    if (from.allday) return '';
    const next = chain(from);
    if (!next.length) return `<small class="tip-chain">${esc(tr('tl.chain_none'))}</small>`;
    return `<div class="tip-chain"><small>${esc(tr('tl.chain'))}</small>${next.map(({ block, minutes }) => {
      const lane = LANES.find(l => l.key === block.lane);
      return `<div class="tip-row"><i class="tip-dot c-${lane.color}"></i>
        <span class="tip-cut">${esc(tr('tl.lane.' + block.lane))}${block.label ? ' · ' + esc(block.label) : ''}</span>
        <span>${esc(tr('tl.offset', { n: minutes || '<1' }))}</span></div>`;
    }).join('')}</div>`;
  }

  // ---------------------------------------------------------------- days before a source's first record
  const HATCH = 6;
  let hatch = {};

  function hatchPattern() {
    const key = `${S.dpr}|${S.colors.line2}`;
    if (hatch.key !== key) {
      const tile = document.createElement('canvas'), n = Math.max(HATCH, Math.round(HATCH * S.dpr)), c = tile.getContext('2d');
      tile.width = tile.height = n;
      c.strokeStyle = S.colors.line2; c.lineWidth = n / HATCH;
      c.beginPath();
      for (const shift of [-n, 0, n]) { c.moveTo(shift - 1, n + 1); c.lineTo(shift + n + 1, -1); }
      c.stroke();
      const pattern = ctx.createPattern(tile, 'repeat');
      pattern.setTransform(new DOMMatrix().scale(HATCH / n));
      hatch = { key, pattern };
    }
    return hatch.pattern;
  }

  /* Where the lane's coverage begins, on the clock the lane is drawn with: local time for hours, UTC days otherwise. */
  function laneStart(lane) {
    const first = S.meta?.lane_first?.[lane.key];
    if (!first) return null;
    if (S.hours) return new Date(first + 'T00:00:00').getTime();
    const t = Date.parse(first + 'T00:00:00Z');
    return S.density.step === 'week' ? t - (new Date(t).getUTCDay() + 6) % 7 * DAY : t;
  }

  function paintUncovered(sm) {
    const spans = [];
    sm.lanes.forEach((lane, i) => {
      const start = laneStart(lane), w = start == null ? 0 : Math.min(S.W, xOf(start));
      if (w > 0) spans.push([sm.topY + i * sm.pitch, w]);
    });
    if (!spans.length) return;
    ctx.beginPath();
    for (const [y, w] of spans) ctx.rect(0, y, w, sm.laneH);
    ctx.fillStyle = S.colors.bg; ctx.fill();
    ctx.fillStyle = hatchPattern(); ctx.fill();
  }

  /* Tooltip line for the lane under the pointer when that moment lies before its first record. */
  function uncoveredHtml(sm, y, t) {
    const lane = sm.lanes[Math.floor((y - sm.topY) / sm.pitch)], start = lane && laneStart(lane);
    if (start == null || t >= start) return '';
    return `<div class="muted">${esc(tr('tl.uncovered', { lane: tr('tl.lane.' + lane.key), date: fmtD(S.meta.lane_first[lane.key]) }))}</div>`;
  }

  // ---------------------------------------------------------------- overview bar: the whole history by month
  const BAR_H = 28;
  const ov = { key: '', dataKey: '', months: [], t0: 0, t1: 1, W: 0, grab: null };
  const bar = () => $('#ov');
  const barX = t => (t - ov.t0) / (ov.t1 - ov.t0) * ov.W;
  const barT = x => ov.t0 + x / ov.W * (ov.t1 - ov.t0);

  async function loadOverview() {
    const { first, last } = S.meta;
    ov.dataKey = first + last;
    const monthStart = (day, add) => Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1 + add, 1);
    ov.t0 = monthStart(first, 0); ov.t1 = monthStart(last, 1);
    try {
      const { buckets } = await api(`/api/density?from=${first}&to=${last}&step=month`);
      ov.months = buckets.map(({ d, ...lanes }) => ({ t0: monthStart(d, 0), t1: monthStart(d, 1),
        n: Object.values(lanes).reduce((a, b) => a + b, 0) }));
    } catch { ov.months = []; }  // the bar still pans without its density
    ov.key = '';
    draw();
  }

  function viewRect() {
    const x0 = Math.max(0, barX(S.t0)), x1 = Math.min(ov.W, barX(S.t1)), grow = Math.max(0, 8 - (x1 - x0)) / 2;
    return [Math.max(0, Math.min(ov.W - 8, x0 - grow)), Math.min(ov.W, Math.max(8, x1 + grow))];
  }

  /* Called from every paint; does nothing until the view, size, colours or data changed. */
  function syncOverview() {
    if (!S.meta?.first || !S.W) return;
    if (ov.dataKey !== S.meta.first + S.meta.last) loadOverview();
    const key = [S.t0, S.t1, S.W, S.dpr, ov.dataKey, ov.months.length, I18N.getLang()].join('|');
    if (key === ov.key) return;
    ov.key = key;
    const el = bar(), c = el.getContext('2d'), C = S.colors, h = el.clientHeight;
    ov.W = el.clientWidth;
    const w = Math.round(ov.W * S.dpr), hh = Math.round(h * S.dpr);
    if (el.width !== w || el.height !== hh) { el.width = w; el.height = hh; }
    c.setTransform(S.dpr, 0, 0, S.dpr, 0, 0);
    c.fillStyle = C.bg2; c.fillRect(0, 0, ov.W, h);
    const base = BAR_H + 3, most = Math.sqrt(Math.max(1, ...ov.months.map(m => m.n)));
    const [v0, v1] = viewRect();
    c.fillStyle = hexA(C.accent, 0.12); c.fillRect(v0, 0, v1 - v0, base);
    for (const m of ov.months) {
      if (!m.n) continue;
      const x = barX(m.t0), bw = Math.max(1, barX(m.t1) - x - 1), bh = Math.max(1.5, Math.sqrt(m.n) / most * BAR_H);
      c.fillStyle = m.t1 > S.t0 && m.t0 < S.t1 ? C.accent : C.line2;
      c.fillRect(x, base - bh, bw, bh);
    }
    c.strokeStyle = C.accent; c.lineWidth = 1.5;
    c.strokeRect(v0 + 0.75, 0.75, Math.max(1, v1 - v0 - 1.5), base - 0.75);
    c.font = '10px system-ui, sans-serif'; c.textBaseline = 'top'; c.fillStyle = C.muted;
    let right = -1e9;
    for (let y = new Date(ov.t0).getUTCFullYear(); Date.UTC(y, 0, 1) < ov.t1; y++) {
      const x = Math.max(4, barX(Date.UTC(y, 0, 1))), tw = c.measureText(y).width;
      if (x < right + 8 || x + tw > ov.W) continue;
      c.fillText(y, x, base + 3);
      right = x + tw;
    }
    el.setAttribute('aria-valuenow', Math.round(Math.min(100, Math.max(0, (barX((S.t0 + S.t1) / 2)) / ov.W * 100))));
    el.setAttribute('aria-valuetext', `${fmtD(toD(S.t0))} – ${fmtD(toD(S.t1))}`);
  }

  function panTo(center) {
    const half = (S.t1 - S.t0) / 2;
    setView(center - half, center + half);
  }

  document.addEventListener('DOMContentLoaded', () => {
    const el = bar();
    el.addEventListener('pointerdown', e => {
      if (!S.meta?.first || e.button) return;
      el.setPointerCapture(e.pointerId);
      const [v0, v1] = viewRect(), inside = e.offsetX >= v0 - 6 && e.offsetX <= v1 + 6;
      // Inside the frame it moves from where it was caught; outside, the frame first jumps under the pointer.
      ov.grab = inside ? barX((S.t0 + S.t1) / 2) - e.offsetX : 0;
      S.scrubbing = true;
      if (!inside) panTo(barT(e.offsetX));
    });
    el.addEventListener('pointermove', e => { if (ov.grab !== null) panTo(barT(e.offsetX + ov.grab)); });
    const end = () => { ov.grab = null; S.scrubbing = false; };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
    el.addEventListener('keydown', e => {  // the arrow keys already pan the whole timeline
      if (e.key !== 'Home' && e.key !== 'End') return;
      e.preventDefault();
      panTo(e.key === 'Home' ? ov.t0 : ov.t1);
    });
    window.addEventListener('defter:lang', () => { if (S.meta?.first && !$('#tl').hidden) setView(S.t0, S.t1); });
  });

  function refreshOverview() {
    if (S.meta?.first) loadOverview();
  }

  return { activeBlock, toggleLock, paintChain, chainHtml, paintUncovered, uncoveredHtml, syncOverview, refreshOverview };
})();
