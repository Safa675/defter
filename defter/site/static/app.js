'use strict';
/* cfv-site istemcisi: yatay zaman çizgisi + çevresinde kuvvet yerleşimli ağ (canvas, d3-force). */

const $ = (s, el = document) => el.querySelector(s);
const DAY = 864e5;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const toT = d => Date.parse(d + 'T12:00:00Z');
const toD = t => new Date(t).toISOString().slice(0, 10);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtD = d => window.I18N ? I18N.fmtDate(d) : d;
const fmtN = n => n >= 1000 ? (n / 1000).toFixed(n >= 1e4 ? 0 : 1) + (window.I18N?.getLang() === 'tr' ? 'b' : 'k') : String(n);
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

async function api(path, opt) {
  const r = await fetch(path, { credentials: 'same-origin', ...opt });
  if (r.status === 401) { location.href = '/login'; throw new Error('giriş'); }
  if (!r.ok) throw new Error(path + ' ' + r.status);
  return r.json();
}
const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

const TYPES = {
  era:       { label: 'Dönem',  color: '--era',       band: 0,    r: [0, 0] },
  milestone: { label: 'Olay',   color: '--milestone', band: 0,    r: [0, 0] },
  person:    { label: 'Kişi',   color: '--person',    band: 0.85, r: [5, 16] },
  chat:      { label: 'Grup',   color: '--chat',      band: 1.35, r: [6, 14] },
  calendar:  { label: 'Takvim', color: '--calendar',  band: 1.55, r: [4, 11] },
  photos:    { label: 'Foto',   color: '--photos',    band: 1.95, r: [5, 15] },
  convo:     { label: 'Sohbet', color: '--convo',     band: 2.25, r: [3, 7] },
  note:      { label: 'Not',    color: '--note',      band: 2.55, r: [3, 6] },
};
const CAT_LABEL = { win: 'Başarı', work: 'İş / Proje', personal: 'Kişisel', health: 'Sağlık', infra: 'Altyapı' };
const CAT_COLOR = { win: 'catWin', work: 'catWork', personal: 'catPersonal', health: 'catHealth', infra: 'catInfra' };
const SRC = { contacts: 'Rehber', phone: 'Telefon', whatsapp: 'WhatsApp', 'iphone-photos': 'Fotoğraflar', email: 'E-posta', linkedin: 'LinkedIn', instagram: 'Instagram' };
const KIND_TOT = { whatsapp: 'mesaj', photo: 'foto', video: 'video', calendar: 'etkinlik', note: 'not', convo: 'sohbet', email: 'e-posta', commit: 'commit' };
for (const kind of ['linkedin', 'instagram', 'linkedin_connection', 'play', 'workout']) {
  Object.defineProperty(KIND_TOT, kind, { get: () => I18N.t('kind.' + kind) });
}
const LANES = [  // names and units: tl.lane.* and tl.unit.* in i18n.js
  { key: 'code', color: 'code' },
  { key: 'email', color: 'email' },
  { key: 'whatsapp', color: 'chat' },
  { key: 'convo', color: 'convo' },
  { key: 'note', color: 'note' },
  { key: 'photo', color: 'photos' },
  { key: 'calendar', color: 'calendar' },
  { key: 'workout', color: 'workout' },
  { key: 'music', color: 'music' },
];
const PIN_COLORS = ['pin1', 'pin2', 'pin3'];
const HOUR_SPAN_DAYS = 4.5;  // /api/hours serves at most 5 days, 0.25 of a day is loaded on each side
const totalsText = t => Object.entries(t || {}).filter(([, n]) => n).sort((a, b) => b[1] - a[1])
  .map(([k, n]) => `${fmtN(n)} ${KIND_TOT[k] || k}`).join(' · ');

// ------------------------------------------------------------------ durum
const S = {
  meta: null, t0: 0, t1: 1, W: 0, H: 0, dpr: 1,
  nodes: new Map(), links: [], density: { step: 'day', buckets: [] }, hours: null,
  eras: [], milestones: [], eraHits: [], msHits: [], hoverEra: null, hoverMs: null,
  pinned: [], cursor: null, hourHits: [], hourHover: null, chainLock: null, scrubbing: false,
  hidden: new Set(), hover: null, selected: null, seq: 0, colors: {}, thumbs: new Map(),
};
const cv = $('#cv'), ctx = cv.getContext('2d');
const axisY = () => Math.round(S.H * 0.56);
const xOf = t => (t - S.t0) / (S.t1 - S.t0) * S.W;
const tOf = x => S.t0 + x / S.W * (S.t1 - S.t0);
const bandGap = () => Math.max(38, S.H * 0.105);

function activeLanes() {
  const totals = S.meta?.lanes || {};
  const present = new Set(Object.entries(totals).filter(([, n]) => n > 0).map(([k]) => k));
  for (const b of S.density.buckets || []) {
    for (const ln of LANES) if (b[ln.key]) present.add(ln.key);
  }
  const out = LANES.filter(ln => present.has(ln.key));
  return out.length ? out : LANES.slice(0, 3);
}

function stripMetrics() {
  const ay = axisY();
  const lanes = activeLanes();
  const laneH = 11, laneGap = 2, pitch = laneH + laneGap;
  const mainH = lanes.length * pitch;
  const topY = ay - Math.round(mainH / 2);
  const axisLineY = topY + mainH + 3;
  const tickLabelY = axisLineY + 7;
  const pinTopY = tickLabelY + 18;
  const pinH = S.pinned.length ? S.pinned.length * pitch + 4 : 0;
  return {
    ay, lanes, laneH, laneGap, pitch, topY, axisLineY, tickLabelY, pinTopY, pinH,
    clearTop: (ay - topY) + 14,
    clearBot: (pinTopY + pinH - ay) + 14,
  };
}

// ------------------------------------------------------------------ kuvvetler
const sim = d3.forceSimulation([])
  .alphaDecay(0.035).velocityDecay(0.38)
  .force('charge', d3.forceManyBody().strength(d => (d.type === 'person' ? -55 : -28) * Math.min(1, S.W / 1200)).distanceMax(260))
  .force('collide', d3.forceCollide(d => d.r + 3).iterations(2))
  .force('link', d3.forceLink([]).id(d => d.id).distance(46).strength(l => l.k === 'member' ? 0.008 : 0.02))
  .force('anchor', alpha => {
    const ay = axisY(), g = bandGap(), sm = stripMetrics();
    for (const d of sim.nodes()) {
      const tx = xOf(d.tt);
      const kx = d.type === 'person' || d.type === 'chat' ? 0.07 : 0.16;
      d.vx += (tx - d.x) * kx * alpha;
      const ty = ay + d.band * g;
      d.vy += (ty - d.y) * 0.18 * alpha;
      // ekran içinde kal
      if (d.y < d.r + 6) d.vy += (d.r + 6 - d.y) * 0.5;
      if (d.y > S.H - d.r - 24) d.vy -= (d.y - (S.H - d.r - 24)) * 0.5;
      // şerit kümesinin kendi tarafında kal
      const gapT = sm.clearTop + d.r, gapB = sm.clearBot + d.r;
      if (d.band < 0 && d.y > ay - gapT) d.vy -= (d.y - (ay - gapT)) * 0.5;
      if (d.band > 0 && d.y < ay + gapB) d.vy += ((ay + gapB) - d.y) * 0.5;
    }
  })
  .on('tick', draw)
  .stop();  // d3 starts ticking at once; the first ticks would paint before loadColors() has run

// ------------------------------------------------------------------ görünüm
function setView(t0, t1, keepNodes = true) {
  const first = toT(S.meta.first) - 60 * DAY, last = toT(S.meta.last) + 60 * DAY;
  let span = Math.min(Math.max(t1 - t0, 0.5 * DAY), (last - first) * 1.15);
  let c = (t0 + t1) / 2;
  c = Math.min(Math.max(c, first + span * 0.2), last - span * 0.2);
  const n0 = c - span / 2, n1 = c + span / 2;
  if (keepNodes) {  // düğümler zamandaki yerlerinde kalsın: ekran x'ini yeni ölçeğe taşı
    for (const d of S.nodes.values()) {
      const t = tOf(d.x);
      d.x = (t - n0) / (n1 - n0) * S.W;
    }
  }
  S.t0 = n0; S.t1 = n1; S.hourHover = null;
  clearTimeout(hashTimer);  // browsers throttle replaceState: write the address once the view rests
  hashTimer = setTimeout(() => {
    if (!$('#tl').hidden) history.replaceState(null, '', `#${toD(S.t0)}..${toD(S.t1)}`);
  }, 200);
  const spanDays = (n1 - n0) / DAY;
  $('#span').textContent = `${fmtD(toD(n0))} – ${fmtD(toD(n1))}${spanDays <= HOUR_SPAN_DAYS ? ' · ' + I18N.t('tl.hour_level') : ''}`;
  scheduleFetch();
  draw();
}

let fetchTimer = 0, hashTimer = 0, fetching = 0;
function scheduleFetch() {
  clearTimeout(fetchTimer);
  fetchTimer = setTimeout(fetchWindow, 160);
  // While the overview bar is dragged, keep one request in flight so the years passing by are not empty.
  if (S.scrubbing && !fetching) fetchWindow();
}

async function fetchWindow() {
  const span = S.t1 - S.t0, spanDays = span / DAY, seq = ++S.seq;
  const d0 = toD(S.t0 - span * 0.12), d1 = toD(S.t1 + span * 0.12);
  const dens0 = toD(S.t0 - span), dens1 = toD(S.t1 + span);
  const reqs = [
    api(`/api/window?from=${d0}&to=${d1}`),
    api(`/api/density?from=${dens0}&to=${dens1}`),
  ];
  const wantHours = spanDays <= HOUR_SPAN_DAYS;
  if (wantHours) {
    const hd0 = toD(S.t0 - 0.25 * DAY), hd1 = toD(S.t1 + 0.25 * DAY);
    reqs.push(api(`/api/hours?from=${hd0}&to=${hd1}`).catch(() => null));
  } else {
    reqs.push(Promise.resolve(null));
  }
  const pinIds = S.pinned.map(p => p.id);
  for (const pid of pinIds) {
    reqs.push(api(`/api/person-strip?id=${pid}&from=${dens0}&to=${dens1}`).catch(() => null));
  }
  fetching++;
  const [w, dens, hrs, ...pinRes] = await Promise.all(reqs).finally(() => { fetching--; });
  if (seq !== S.seq) return;  // daha yeni istek var
  S.density = dens;
  S.hours = wantHours ? hrs : null;
  for (let i = 0; i < pinIds.length; i++) {
    const p = S.pinned.find(x => x.id === pinIds[i]);
    if (p && pinRes[i]) { p.buckets = pinRes[i].buckets || []; p.step = pinRes[i].step || dens.step; }
  }
  mergeData(w);
}

function jitter(id) {  // kimlikten kararlı 0..1: aynı düğüm her yüklemede aynı yükseklikte
  let h = 2166136261;
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619);
  return ((h >>> 0) % 1000) / 1000;
}

function radius(d, maxW) {
  const [a, b] = TYPES[d.type].r;
  return a + (b - a) * Math.sqrt(Math.min(1, d.w / (maxW || 1)));
}

function mergeData(w) {
  const ay = axisY(), g = bandGap(), sm = stripMetrics();
  S.eras = w.eras || [];
  S.milestones = w.milestones || [];
  const maxW = {};
  for (const n of w.nodes) maxW[n.type] = Math.max(maxW[n.type] || 0, n.w);
  const next = new Map();
  for (const n of w.nodes) {
    if (S.hidden.has(n.type)) continue;
    let d = S.nodes.get(n.id);
    const tt = toT(n.type === 'photos' ? n.tmid : n.t);
    if (!d) {
      const startY = Math.max(ay + sm.clearBot + 16, ay + TYPES[n.type].band * g + (Math.random() - .5) * g * 0.5);
      d = { x: xOf(tt) + (Math.random() - .5) * 20, y: Math.min(S.H - 28, startY), vx: 0, vy: 0 };
    }
    Object.assign(d, n, { tt, band: TYPES[n.type].band * (1 + 0.35 * jitter(n.id)) });
    d.r = radius(d, maxW[n.type]);
    next.set(n.id, d);
  }
  S.nodes = next;
  S.links = w.links.filter(l => next.has(l.s) && next.has(l.t)).map(l => ({ source: l.s, target: l.t, k: l.k, n: l.n }));
  S.adj = new Map();
  for (const l of S.links) {
    for (const [a, b] of [[l.source, l.target], [l.target, l.source]]) {
      if (!S.adj.has(a)) S.adj.set(a, new Set());
      S.adj.get(a).add(b);
    }
  }
  sim.nodes([...next.values()]);
  sim.force('link').links(S.links);
  sim.alpha(Math.max(sim.alpha(), 0.5)).restart();
}

// ------------------------------------------------------------------ çizim
let drawQueued = false;
function draw() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; paint(); });
}

function ticks() {
  const span = (S.t1 - S.t0) / DAY, out = [];
  const d0 = new Date(S.t0), d1 = new Date(S.t1), MONTHS = I18N.months();
  if (span <= HOUR_SPAN_DAYS) {
    const stepH = span <= 1.2 ? 3 : S.W / span < 160 ? 12 : 6;
    const start = new Date(d0.getFullYear(), d0.getMonth(), d0.getDate(), 0, 0, 0, 0);
    for (let t = start.getTime(); t <= S.t1 + stepH * 3600e3; t += stepH * 3600e3) {
      const x = new Date(t);
      const h = x.getHours();
      const major = h === 0;
      const label = major ? `${x.getDate()} ${MONTHS[x.getMonth()]}` : `${String(h).padStart(2, '0')}:00`;
      out.push({ t, label, major });
    }
    return out;
  }
  if (span > 1500) {
    for (let y = d0.getUTCFullYear(); y <= d1.getUTCFullYear() + 1; y++) out.push({ t: Date.UTC(y, 0, 1), label: String(y), major: true });
  } else if (span > 200) {
    for (let y = d0.getUTCFullYear(), m = d0.getUTCMonth(); Date.UTC(y, m, 1) <= S.t1 + 31 * DAY; m++) {
      if (m > 11) { m = 0; y++; }
      const step = span > 700 ? 3 : 1;
      if (m % step === 0) out.push({ t: Date.UTC(y, m, 1), label: m === 0 ? String(y) : MONTHS[m], major: m === 0 });
    }
  } else if (span > 45) {
    let t = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), d0.getUTCDate());
    t -= ((new Date(t).getUTCDay() + 6) % 7) * DAY;
    for (; t <= S.t1; t += 7 * DAY) {
      const x = new Date(t);
      out.push({ t, label: `${x.getUTCDate()} ${MONTHS[x.getUTCMonth()]}`, major: x.getUTCDate() <= 7 });
    }
  } else {
    const every = span > 20 ? 2 : 1;
    for (let t = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), d0.getUTCDate()); t <= S.t1; t += DAY) {
      const x = new Date(t);
      if ((x.getUTCDate() - 1) % every) continue;
      out.push({ t, label: x.getUTCDate() === 1 ? `1 ${MONTHS[x.getUTCMonth()]}` : String(x.getUTCDate()), major: x.getUTCDate() === 1 });
    }
  }
  return out;
}

function thumb(mid) {
  let img = S.thumbs.get(mid);
  if (!img) {
    img = new Image();
    img.onload = draw;
    img.src = `/api/thumb/${mid}?s=240`;
    S.thumbs.set(mid, img);
    if (S.thumbs.size > 400) S.thumbs.delete(S.thumbs.keys().next().value);
  }
  return img.complete && img.naturalWidth ? img : null;
}

function drawLanePill(label, y, laneH, col) {
  ctx.font = '600 10px system-ui, sans-serif';
  const tw = ctx.measureText(label).width;
  const pw = tw + 16;
  ctx.fillStyle = hexA(S.colors.bg2, 0.9);
  roundRect(6, y, pw, laneH, 3);
  ctx.fill();
  ctx.fillStyle = col;
  ctx.beginPath(); ctx.arc(12, y + laneH / 2, 2.5, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = S.colors.text;
  ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
  ctx.fillText(label, 18, y + laneH / 2 + 0.5);
}

function eraTitle(era) {
  return era.source === 'calendar' && era.titles.length > 1 ? I18N.t('tl.term.' + era.term, { year: era.year }) : era.title;
}

function catCol(cat) {
  return S.colors[CAT_COLOR[cat] || 'catWork'] || S.colors.accent;
}

function drawErasAndMilestones(sm) {
  const { W } = S, C = S.colors;
  S.eraHits = [];
  S.msHits = [];

  // ZONE 1: Dönem bantları (yatay bölümler, üstte)
  let eraBottom = S.pinned.length ? 68 : 40;
  if (!S.hidden.has('era') && S.eras.length) {
    const eraH = 19, eraGap = 5, rows = [];
    const maxEraRows = Math.max(1, Math.min(4, Math.floor((sm.topY - eraBottom - 80) / (eraH + eraGap))));
    for (const era of S.eras) {
      const raw0 = xOf(toT(era.start) - DAY / 2);
      const raw1 = xOf(toT(era.end) + DAY / 2);
      if (raw1 < 4 || raw0 > W - 4) continue;
      const x0 = Math.max(10, raw0), x1 = Math.min(W - 10, Math.max(raw0 + 28, raw1));
      const bw = x1 - x0;
      if (bw < 12) continue;
      let row = rows.findIndex(taken => !taken.some(([a, b]) => x0 < b + 8 && x1 + 8 > a));
      if (row === -1) {
        if (rows.length >= maxEraRows) continue;
        row = rows.push([]) - 1;
      }
      rows[row].push([x0, x1]);
      const y = eraBottom + row * (eraH + eraGap);
      const col = catCol(era.category);
      const isHover = S.hoverEra === era;
      ctx.fillStyle = hexA(col, (isHover ? 0.28 : 0.14) * (era.suggested ? 0.5 : 1));
      roundRect(x0, y, bw, eraH, 5);
      ctx.fill();
      ctx.strokeStyle = hexA(col, isHover ? 0.9 : 0.45);
      ctx.lineWidth = 1;
      if (era.suggested) ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = col;
      roundRect(x0, y, 3, eraH, 2);
      ctx.fill();
      if (bw >= 36) {
        ctx.save();
        ctx.beginPath(); ctx.rect(x0 + 6, y, bw - 10, eraH); ctx.clip();
        ctx.font = '600 11px system-ui, sans-serif';
        ctx.fillStyle = C.text;
        ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
        ctx.fillText(eraTitle(era) + (era.ongoing ? ' →' : ''), x0 + 8, y + eraH / 2 + 0.5);
        ctx.restore();
      }
      S.eraHits.push({ x0, x1, y0: y, y1: y + eraH, era });
    }
    if (rows.length) eraBottom += rows.length * (eraH + eraGap) + 8;
  }

  // ZONE 2: Yaşam olayları & dönüm noktaları (tam tarih X'inde, çakışmasız kademeli satırlar)
  if (!S.hidden.has('milestone') && S.milestones.length) {
    const pillH = 22, rowGap = 6, pitch = pillH + rowGap;
    const availH = sm.topY - eraBottom - 16;
    const maxRows = Math.max(1, Math.min(9, Math.floor(availH / pitch)));
    const bottomRowY = sm.topY - 14 - pillH;
    const rows = Array.from({ length: maxRows }, () => []);
    const placed = [];

    // Önce Tier 1, ardından kazanımlar (win) ve en güncel dönüm noktaları yerleştirilsin
    const catRank = c => c === 'win' ? 0 : 1;
    const ordered = [...S.milestones].sort((a, b) =>
      (a.tier - b.tier) || (catRank(a.category) - catRank(b.category)) || b.t.localeCompare(a.t)
    );
    for (const ms of ordered) {
      const anchorX = xOf(toT(ms.t));
      if (anchorX < -20 || anchorX > W + 20) continue;
      const tier1 = ms.tier === 1;
      ctx.font = (tier1 ? '600 ' : '500 ') + '11.5px system-ui, sans-serif';
      const maxChars = tier1 ? 30 : 26;
      const label = ms.title.length > maxChars ? ms.title.slice(0, maxChars - 1) + '…' : ms.title;
      const pw = Math.min(240, ctx.measureText(label).width + 24);
      const px0 = Math.max(8, Math.min(W - pw - 8, anchorX - pw / 2));
      const px1 = px0 + pw;

      let chosen = -1;
      for (let r = 0; r < maxRows; r++) {
        if (!rows[r].some(([a, b]) => px0 < b + 6 && px1 + 6 > a)) {
          chosen = r;
          rows[r].push([px0, px1]);
          break;
        }
      }
      if (chosen === -1) continue;
      const py = bottomRowY - chosen * pitch;
      placed.push({ ms, anchorX, px0, px1, py, pw, pillH, label, tier1 });
    }

    // Önce dikey saplar (stems), üstüne hap etiketler (pills)
    for (const p of placed) {
      const col = catCol(p.ms.category);
      const isHover = S.hoverMs === p.ms;
      ctx.strokeStyle = hexA(col, isHover ? 0.95 : (p.tier1 ? 0.42 : 0.24));
      ctx.lineWidth = isHover ? 1.6 : 1;
      ctx.beginPath();
      ctx.moveTo(p.anchorX + .5, p.py + p.pillH);
      ctx.lineTo(p.anchorX + .5, sm.topY);
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.beginPath(); ctx.arc(p.anchorX + .5, sm.topY, isHover ? 3 : 2, 0, Math.PI * 2); ctx.fill();
    }
    for (const p of placed) {
      const col = catCol(p.ms.category);
      const isHover = S.hoverMs === p.ms;
      ctx.fillStyle = isHover ? C.bg3 : C.bg2;
      roundRect(p.px0, p.py, p.pw, p.pillH, 6);
      ctx.fill();
      ctx.strokeStyle = hexA(col, isHover ? 1.0 : (p.tier1 ? 0.7 : 0.4));
      ctx.lineWidth = isHover ? 1.4 : 1;
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.beginPath(); ctx.arc(p.px0 + 9, p.py + p.pillH / 2, p.tier1 ? 3.2 : 2.6, 0, Math.PI * 2); ctx.fill();
      ctx.font = (p.tier1 ? '600 ' : '500 ') + '11.5px system-ui, sans-serif';
      ctx.fillStyle = isHover || p.tier1 ? C.text : C.muted;
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText(p.label, p.px0 + 17, p.py + p.pillH / 2 + 0.5);
      S.msHits.push({ x0: p.px0, x1: p.px1, y0: p.py, y1: p.py + p.pillH, ms: p.ms });
    }
  }
}

function paint() {
  const { W, H } = S, C = S.colors, sm = stripMetrics();
  const spanDays = (S.t1 - S.t0) / DAY;
  const hourMode = spanDays <= HOUR_SPAN_DAYS && S.hours;
  S.hourHits = [];
  ctx.setTransform(S.dpr, 0, 0, S.dpr, 0, 0);
  ctx.fillStyle = C.bg; ctx.fillRect(0, 0, W, H);

  drawErasAndMilestones(sm);

  // çok şeritli ısı şeritleri (veya ≤3,2 günde saat blokları)
  const bs = S.density.buckets || [];
  for (let i = 0; i < sm.lanes.length; i++) {
    const y = sm.topY + i * sm.pitch;
    ctx.fillStyle = C.bg3;
    ctx.fillRect(0, y, W, sm.laneH);
  }
  TimelineExtras.paintUncovered(sm);
  const laneIdx = Object.fromEntries(sm.lanes.map((ln, idx) => [ln.key, idx]));
  if (hourMode) {
    for (const blk of S.hours.blocks || []) {
      const idx = laneIdx[blk.lane];
      if (idx == null) continue;
      const x0 = xOf(blk.t0), x1 = Math.max(x0 + 4, xOf(blk.t1));
      if (x1 < 0 || x0 > W) continue;
      const y = sm.topY + idx * sm.pitch;
      const col = C[sm.lanes[idx].color];
      const alpha = Math.min(1, 0.35 + 0.65 * Math.log1p(blk.n) / Math.log1p(12));
      const idle = blk.avail && blk.avail !== 'busy';  // free or read-only calendar entry: outline only
      ctx.fillStyle = hexA(col, idle ? 0.1 : alpha);
      roundRect(x0, y + 0.5, x1 - x0, sm.laneH - 1, 2);
      ctx.fill();
      if (idle) { ctx.strokeStyle = hexA(col, 0.6); ctx.lineWidth = 1; ctx.stroke(); }
      S.hourHits.push({ x0, x1, y0: y, y1: y + sm.laneH, block: blk });
    }
    const now = Date.now();
    if (now >= S.t0 && now <= S.t1) {
      const nx = xOf(now);
      ctx.strokeStyle = C.accent; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.moveTo(nx, sm.topY - 4); ctx.lineTo(nx, sm.axisLineY + 6); ctx.stroke();
    }
  } else if (bs.length) {
    const stepMs = (S.density.step === 'week' ? 7 : 1) * DAY;
    const bw = Math.max(1.5, xOf(S.t0 + stepMs) - xOf(S.t0) - (stepMs / (S.t1 - S.t0) * W > 4 ? 1 : 0));
    const maxOf = {};
    for (const ln of sm.lanes) maxOf[ln.key] = 1;
    for (const b of bs) {
      for (const ln of sm.lanes) if (b[ln.key]) maxOf[ln.key] = Math.max(maxOf[ln.key], b[ln.key]);
    }
    for (let i = 0; i < sm.lanes.length; i++) {
      const ln = sm.lanes[i], y = sm.topY + i * sm.pitch, col = C[ln.color], mx = Math.log1p(maxOf[ln.key]);
      for (const b of bs) {
        const v = b[ln.key];
        if (!v) continue;
        const x = xOf(Date.parse(b.d + 'T00:00:00Z'));
        if (x + bw < 0 || x > W) continue;
        const alpha = 0.22 + 0.78 * (Math.log1p(v) / (mx || 1));
        ctx.fillStyle = hexA(col, alpha);
        ctx.fillRect(x, y, bw, sm.laneH);
      }
    }
  }
  for (let i = 0; i < sm.lanes.length; i++) {
    drawLanePill(I18N.t('tl.lane.' + sm.lanes[i].key), sm.topY + i * sm.pitch, sm.laneH, C[sm.lanes[i].color]);
  }

  // eksen + işaretler
  ctx.strokeStyle = C.line2; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.moveTo(0, sm.axisLineY); ctx.lineTo(W, sm.axisLineY); ctx.stroke();
  ctx.font = '11px system-ui, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  let lastTickRight = -1e9;
  for (const tk of ticks()) {
    const x = xOf(tk.t);
    if (x < -40 || x > W + 40) continue;
    ctx.strokeStyle = tk.major ? C.line2 : C.line; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x + .5, sm.axisLineY - (tk.major ? 4 : 2)); ctx.lineTo(x + .5, sm.axisLineY + (tk.major ? 5 : 3)); ctx.stroke();
    const lw = ctx.measureText(tk.label).width;
    if (x - lw / 2 > lastTickRight + 6) {
      ctx.fillStyle = tk.major ? C.text : C.muted;
      ctx.fillText(tk.label, x, sm.tickLabelY);
      lastTickRight = x + lw / 2;
    }
  }

  // iğneli kişi şeritleri (iz şeridi, en çok 3)
  if (S.pinned.length) {
    for (let i = 0; i < S.pinned.length; i++) {
      const p = S.pinned[i], y = sm.pinTopY + i * sm.pitch, col = C[p.color];
      ctx.fillStyle = C.bg3;
      ctx.fillRect(0, y, W, sm.laneH);
      const pbs = p.buckets || [];
      if (pbs.length) {
        const pStepMs = ((p.step || S.density.step) === 'week' ? 7 : 1) * DAY;
        const pbw = Math.max(2, xOf(S.t0 + pStepMs) - xOf(S.t0) - (pStepMs / (S.t1 - S.t0) * W > 4 ? 1 : 0));
        let mx = 1;
        for (const b of pbs) mx = Math.max(mx, b.total || 0);
        const lm = Math.log1p(mx);
        for (const b of pbs) {
          if (!b.total) continue;
          const x = xOf(Date.parse(b.d + 'T00:00:00Z'));
          if (x + pbw < 0 || x > W) continue;
          ctx.fillStyle = hexA(col, 0.25 + 0.75 * (Math.log1p(b.total) / (lm || 1)));
          ctx.fillRect(x, y, pbw, sm.laneH);
        }
      }
      const shortName = p.name.length > 18 ? p.name.slice(0, 17) + '…' : p.name;
      drawLanePill(shortName, y, sm.laneH, col);
    }
  }

  if (hourMode) TimelineExtras.paintChain(sm, laneIdx);

  // çapraz imleç (boş şerit üzerinde gezinirken)
  if (S.cursor && !S.hover && !drag) {
    ctx.strokeStyle = hexA(C.text, 0.26); ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(S.cursor.x + .5, sm.topY - 6);
    ctx.lineTo(S.cursor.x + .5, sm.pinTopY + sm.pinH + 4);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  const focus = S.hover || S.selected;
  const near = focus ? (S.adj?.get(focus.id) || new Set()) : null;
  const pinnedNodeIds = new Set(S.pinned.map(p => 'p:' + p.id));
  const lit = d => !focus || d === focus || near.has(d.id);

  // seçili/üzerindeki düğümün zamanı: çizgiye ince sap
  if (focus) {
    for (const d of [focus, ...[...near].map(id => S.nodes.get(id)).filter(Boolean)]) {
      ctx.strokeStyle = C[d.type + 'A']; ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(d.x, d.y); ctx.lineTo(xOf(d.tt), sm.axisLineY); ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  // bağlar: yalnız odak / seçili / iğneli düğüm için (spagetti yok)
  for (const l of S.links) {
    const a = l.source, b = l.target;
    if (typeof a !== 'object') continue;
    const on = focus && (a === focus || b === focus);
    const pinOn = !focus && (pinnedNodeIds.has(a.id) || pinnedNodeIds.has(b.id));
    if (!on && !pinOn) continue;
    ctx.strokeStyle = on ? C.linkOn : C.link;
    ctx.lineWidth = on ? 1.4 : 1;
    ctx.globalAlpha = on ? 0.9 : 0.55;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  ctx.globalAlpha = 1;

  // düğümler
  for (const d of S.nodes.values()) {
    ctx.globalAlpha = lit(d) ? 1 : 0.28;
    const col = C[d.type];
    if (d.type === 'calendar') {
      const s = d.r * 1.6;
      ctx.fillStyle = col; roundRect(d.x - s / 2, d.y - s / 2, s, s, 3); ctx.fill();
    } else if (d.type === 'photos') {
      const img = d.r >= 9 ? thumb(d.media) : null;
      ctx.save(); ctx.beginPath(); ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
      if (img) { ctx.clip(); const s = d.r * 2; ctx.drawImage(img, d.x - d.r, d.y - d.r, s, s); }
      else { ctx.fillStyle = col; ctx.fill(); }
      ctx.restore();
      ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2); ctx.stroke();
    } else if (d.type === 'convo') {
      ctx.fillStyle = col; roundRect(d.x - d.r * 1.3, d.y - d.r * 0.85, d.r * 2.6, d.r * 1.7, 3); ctx.fill();
    } else if (d.type === 'note') {
      ctx.fillStyle = col; ctx.beginPath();
      ctx.moveTo(d.x, d.y - d.r * 1.3); ctx.lineTo(d.x + d.r * 1.1, d.y); ctx.lineTo(d.x, d.y + d.r * 1.3); ctx.lineTo(d.x - d.r * 1.1, d.y);
      ctx.closePath(); ctx.fill();
    } else {
      ctx.fillStyle = col; ctx.beginPath(); ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2); ctx.fill();
      if (d.type === 'chat') { ctx.fillStyle = C.bg; ctx.beginPath(); ctx.arc(d.x, d.y, d.r * 0.45, 0, Math.PI * 2); ctx.fill(); }
    }
    if (d === S.selected) {
      ctx.strokeStyle = C.text; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(d.x, d.y, d.r + 4, 0, Math.PI * 2); ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;

  // etiketler: önce odak ve komşular, sonra büyükten küçüğe; çakışan etiket çizilmez
  ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.lineJoin = 'round';
  const prio = d => d === focus ? 1e9 : (near && near.has(d.id)) ? 1e8 + d.r :
    focus ? -1 : d.type === 'person' ? 100 + d.r : d.type === 'chat' ? 90 + d.r :
    d.type === 'calendar' ? (spanDays < 60 || d.r >= 9 ? 50 + d.r : -1) :
    d.type === 'photos' ? (spanDays < 40 ? 20 + d.r : -1) : (d.type === 'note' || d.type === 'convo') && spanDays < 25 ? 10 : -1;
  const cand = [...S.nodes.values()].map(d => [prio(d), d]).filter(x => x[0] >= 0).sort((a, b) => b[0] - a[0]);
  const boxes = [];
  for (const [, d] of cand) {
    ctx.font = (d.type === 'person' ? '600 ' : '') + '12px system-ui, sans-serif';
    const label = d.label.length > 28 ? d.label.slice(0, 27) + '…' : d.label;
    const y = d.y + d.r * (d.type === 'note' ? 1.3 : d.type === 'calendar' ? 0.8 : d.type === 'convo' ? 0.85 : 1) + 4;
    const w = ctx.measureText(label).width + 6, box = [d.x - w / 2, y, d.x + w / 2, y + 14];
    if (d !== focus && boxes.some(o => box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1])) continue;
    boxes.push(box);
    ctx.strokeStyle = C.bg; ctx.lineWidth = 4; ctx.strokeText(label, d.x, y);
    ctx.fillStyle = lit(d) ? C.text : C.muted; ctx.fillText(label, d.x, y);
  }
  TimelineExtras.syncOverview();
}

function roundRect(x, y, w, h, r) {
  ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}

function resize() {
  const r = cv.getBoundingClientRect();
  S.dpr = window.devicePixelRatio || 1;
  const oldW = S.W || r.width;
  S.W = r.width; S.H = r.height;
  cv.width = Math.round(r.width * S.dpr); cv.height = Math.round(r.height * S.dpr);
  for (const d of S.nodes.values()) d.x *= S.W / oldW;
  sim.force('charge').strength(sim.force('charge').strength());  // genişliğe göre yeniden hesapla
  sim.alpha(Math.max(sim.alpha(), 0.3)).restart();
  draw();
}

function loadColors() {
  const C = S.colors;
  for (const k of ['bg', 'bg2', 'bg3', 'line', 'line2', 'text', 'muted', 'accent', 'person', 'calendar', 'photos', 'note', 'chat', 'convo', 'code', 'email', 'workout', 'music', 'era', 'milestone', 'pin1', 'pin2', 'pin3']) {
    C[k] = css('--' + k);
  }
  C.catWin = css('--cat-win'); C.catWork = css('--cat-work'); C.catPersonal = css('--cat-personal');
  C.catHealth = css('--cat-health'); C.catInfra = css('--cat-infra');
  for (const k of ['person', 'calendar', 'photos', 'note', 'chat', 'convo', 'code', 'email']) {
    C[k + 'A'] = hexA(C[k], k === 'chat' || k === 'photos' ? 0.32 : 0.55);
  }
  C.link = hexA(C.muted, 0.25); C.linkOn = hexA(C.text, 0.78);
}
function hexA(hex, a) {
  const n = parseInt(hex.replace('#', ''), 16);
  return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`;
}

// ------------------------------------------------------------------ etkileşim
function hit(x, y) {
  let best = null, bd = Infinity;
  for (const d of S.nodes.values()) {
    const dd = Math.hypot(d.x - x, d.y - y);
    if (dd < d.r + 5 && dd < bd) { best = d; bd = dd; }
  }
  return best;
}

function hitHour(x, y, slop = 2) {  // nearest block in the lane; of two under the pointer, the shorter one
  let best = null, score = Infinity;
  for (const h of S.hourHits) {
    if (y < h.y0 - 1 || y > h.y1 + 1) continue;
    const off = Math.max(h.x0 - x, x - h.x1, 0), rank = off * 1e4 + h.x1 - h.x0;
    if (off <= slop && rank < score) { best = h.block; score = rank; }
  }
  return best;
}

function hitMilestone(x, y) {
  for (let i = S.msHits.length - 1; i >= 0; i--) {
    const h = S.msHits[i];
    if (x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1) return h.ms;
  }
  return null;
}

function hitEra(x, y) {
  for (let i = S.eraHits.length - 1; i >= 0; i--) {
    const h = S.eraHits[i];
    if (x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1) return h.era;
  }
  return null;
}

const ptrs = new Map();
let drag = null, pinch = null;
cv.addEventListener('pointerdown', e => {
  cv.setPointerCapture(e.pointerId);
  ptrs.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
  if (ptrs.size === 2) {
    const [a, b] = [...ptrs.values()];
    pinch = { dist: Math.hypot(a.x - b.x, a.y - b.y), t0: S.t0, t1: S.t1, cx: (a.x + b.x) / 2 };
    drag = null; return;
  }
  const ms = hitMilestone(e.offsetX, e.offsetY);
  const era = ms ? null : hitEra(e.offsetX, e.offsetY);
  const n = (ms || era) ? null : hit(e.offsetX, e.offsetY);
  const hb = (ms || era || n) ? null : hitHour(e.offsetX, e.offsetY, e.pointerType === 'touch' ? 10 : 2);
  drag = { node: n, ms, era, hourBlock: hb, x: e.offsetX, y: e.offsetY, t0: S.t0, t1: S.t1, moved: false };
  if (n) { n.fx = n.x; n.fy = n.y; sim.alphaTarget(0.25).restart(); }
  cv.classList.add('dragging');
});
cv.addEventListener('pointermove', e => {
  if (ptrs.has(e.pointerId)) ptrs.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
  if (pinch && ptrs.size === 2) {
    const [a, b] = [...ptrs.values()];
    const f = pinch.dist / Math.max(20, Math.hypot(a.x - b.x, a.y - b.y));
    const tc = pinch.t0 + pinch.cx / S.W * (pinch.t1 - pinch.t0);
    setView(tc - (tc - pinch.t0) * f, tc + (pinch.t1 - tc) * f);
    return;
  }
  if (drag) {
    const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (drag.node) { drag.node.fx = e.offsetX; drag.node.fy = e.offsetY; draw(); }
    else if (drag.moved) {
      const dt = dx / S.W * (drag.t1 - drag.t0);
      tip.hidden = true;
      setView(drag.t0 - dt, drag.t1 - dt);
    }
    return;
  }
  const ms = hitMilestone(e.offsetX, e.offsetY);
  const era = ms ? null : hitEra(e.offsetX, e.offsetY);
  const n = (ms || era) ? null : hit(e.offsetX, e.offsetY);
  const hb = (ms || era || n) ? null : hitHour(e.offsetX, e.offsetY);
  S.cursor = { x: e.offsetX, y: e.offsetY };
  const changed = n !== S.hover || ms !== S.hoverMs || era !== S.hoverEra;
  S.hover = n; S.hoverMs = ms; S.hoverEra = era; S.hourHover = hb;
  cv.classList.toggle('hover', !!(ms || era || n || hb));
  if (ms) {
    showMilestoneTip(ms, e.offsetX, e.offsetY);
  } else if (era) {
    showEraTip(era, e.offsetX, e.offsetY);
  } else if (n) {
    showTip(n, e.offsetX, e.offsetY);
  } else {
    showCrosshairTip(e.offsetX, e.offsetY, hb);
  }
  if (changed || (!n && !ms && !era)) draw();
});
const endPtr = e => {
  ptrs.delete(e.pointerId);
  if (ptrs.size < 2) pinch = null;
  cv.classList.remove('dragging');
  if (!drag) return;
  const d = drag; drag = null;
  if (d.node) { d.node.fx = d.node.fy = null; sim.alphaTarget(0); }
  if (!d.moved && e.type === 'pointerup') {
    if (d.ms) openMilestone(d.ms);
    else if (d.era) openEra(d.era);
    else if (d.node) select(d.node);
    else if (d.hourBlock) {  // keep this block's arcs on screen; a second click lets them go
      const locked = TimelineExtras.toggleLock(d.hourBlock);
      if (e.pointerType === 'touch') {
        S.hourHover = null;
        if (locked) showCrosshairTip(d.x, d.y, d.hourBlock); else tip.hidden = true;
      }
      if (d.hourBlock.eid && locked) openEvent(d.hourBlock.eid, d.hourBlock.lane);
      draw();
    } else { S.selected = null; S.chainLock = null; tip.hidden = true; closePanel(); draw(); }
  }
};
cv.addEventListener('pointerup', endPtr);
cv.addEventListener('pointercancel', endPtr);
cv.addEventListener('pointerleave', e => {
  if (e.pointerType === 'touch' && S.chainLock) return;  // a finger always leaves: keep what the tap opened
  if (!drag) { S.hover = null; S.hoverMs = null; S.hoverEra = null; S.hourHover = null; S.cursor = null; showTip(null); draw(); }
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {  // yatay kaydırma
    const dt = (e.deltaX || e.deltaY) / S.W * (S.t1 - S.t0);
    return setView(S.t0 + dt, S.t1 + dt);
  }
  const f = Math.exp(e.deltaY * (e.deltaMode ? 0.05 : 0.0015));
  const tc = tOf(e.offsetX);
  setView(tc - (tc - S.t0) * f, tc + (S.t1 - tc) * f);
}, { passive: false });
cv.addEventListener('dblclick', e => {
  const era = hitEra(e.offsetX, e.offsetY);
  if (era) return zoomTo(era.start, era.end, 7);
  const ms = hitMilestone(e.offsetX, e.offsetY);
  if (ms) return zoomTo(ms.t, ms.t, 10);
  const n = hit(e.offsetX, e.offsetY);
  if (n && n.type === 'photos') return zoomTo(n.from, n.to, 2);
  if (n && n.t0) return zoomTo(n.t0, n.t1, 10);
  const tc = tOf(e.offsetX), span = (S.t1 - S.t0) / 3;
  setView(tc - span / 2, tc + span / 2);
});
window.addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT' || $('#tl').hidden) return;
  const span = S.t1 - S.t0;
  if (e.key === 'ArrowLeft') setView(S.t0 - span * 0.15, S.t1 - span * 0.15);
  else if (e.key === 'ArrowRight') setView(S.t0 + span * 0.15, S.t1 + span * 0.15);
  else if (e.key === '+' || e.key === '=') setView(S.t0 + span * 0.2, S.t1 - span * 0.2);
  else if (e.key === '-') setView(S.t0 - span * 0.25, S.t1 + span * 0.25);
  else if (e.key === 'Escape') { closePanel(); $('#lightbox').hidden = true; S.chainLock = null; draw(); }
});

function zoomTo(d0, d1, padDays = 0) {
  setView(toT(d0) - padDays * DAY - DAY / 2, toT(d1) + padDays * DAY + DAY / 2);
}

const tip = $('#tip');
function placeTip(x, y) {
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  tip.style.left = Math.min(x + 14, S.W - r.width - 8) + 'px';
  tip.style.top = Math.max(8, y - r.height - 10) + 'px';
}

function showMilestoneTip(ms, x, y) {
  const cat = CAT_LABEL[ms.category] || 'Olay';
  tip.innerHTML = `<b>${esc(ms.title)}</b>
    <span class="muted">${esc(cat)} · ${fmtD(ms.t)}</span>
    ${ms.summary ? `<div class="muted">${esc(ms.summary.slice(0, 140))}${ms.summary.length > 140 ? '…' : ''}</div>` : ''}`;
  placeTip(x, y);
}

const eraKind = era => era.suggested ? I18N.t('tl.suggested') : CAT_LABEL[era.category] ? I18N.t('tl.cat.' + era.category) : I18N.t('type.era');
const eraSpan = era => `${fmtD(era.start)} – ${era.ongoing && !era.suggested ? I18N.t('tl.ongoing') : fmtD(era.end)}`;

function showEraTip(era, x, y) {
  const summary = era.suggested ? era.titles.join(' · ') : era.summary || '';
  tip.innerHTML = `<b>${esc(eraTitle(era))}</b>
    <span class="muted">${esc(eraKind(era))} · ${esc(eraSpan(era))}</span>
    ${summary ? `<div class="muted">${esc(summary.slice(0, 140))}</div>` : ''}
    <small class="muted">${esc(I18N.t('tl.era_zoom_hint'))}</small>`;
  placeTip(x, y);
}

function openMilestone(ms) {
  if (ms.eid) return openEvent(ms.eid, ms.kind === 'milestone' ? 'milestone' : 'note');
  openPanel(`<div class="kind">${esc(CAT_LABEL[ms.category] || 'Olay')}</div>
    <h2>${esc(ms.title)}</h2>
    <div class="muted">${fmtD(ms.t)}</div>
    ${ms.summary ? `<h3>Özet</h3><div>${esc(ms.summary)}</div>` : ''}
    <div class="row"><button class="link" data-zoom="1">Bu tarihe in</button></div>`);
  $('.kind', pbody).style.color = catCol(ms.category);
  pbody.querySelector('[data-zoom]')?.addEventListener('click', () => zoomTo(ms.t, ms.t, 10));
}

function openEra(era) {
  if (era.eid) return openEvent(era.eid, 'era');
  openPanel(`<div class="kind">${esc(eraKind(era))}</div>
    <h2>${esc(eraTitle(era))}</h2>
    <div class="muted">${esc(eraSpan(era))}${era.meetings ? ' · ' + esc(I18N.t('tl.meetings', { n: era.meetings })) : ''}</div>
    ${era.summary ? `<h3>${esc(I18N.t('tl.era_summary'))}</h3><div>${esc(era.summary)}</div>` : ''}
    ${era.suggested ? `<h3>${esc(I18N.t('tl.era_courses'))}</h3>${era.titles.map(x => `<div class="row">${esc(x)}</div>`).join('')}` : ''}
    <div class="row"><button class="link" data-zoom="1">${esc(I18N.t('tl.era_zoom'))}</button></div>`);
  $('.kind', pbody).style.color = catCol(era.category);
  pbody.querySelector('[data-zoom]')?.addEventListener('click', () => zoomTo(era.start, era.end, 7));
}

function showTip(d, x, y) {
  if (!d) { tip.hidden = true; return; }
  let sub = '';
  if (d.type === 'person') sub = `${totalsText(d.counts)}<br><small>${fmtD(d.t0)} – ${fmtD(d.t1)}</small>`;
  else if (d.type === 'calendar') sub = `${fmtD(d.t)}${d.allday ? ' · ' + I18N.t('tl.all_day') : ''}${d.avail && d.avail !== 'busy' ? ' · ' + I18N.t('tl.avail.' + d.avail) : ''}${d.photos ? ` · ${d.photos} foto` : ''}`;
  else if (d.type === 'photos') sub = d.from === d.to ? fmtD(d.from) : `${fmtD(d.from)} – ${fmtD(d.to)}`;
  else if (d.type === 'chat') sub = `${fmtN(d.n)} mesaj (bu aralıkta)`;
  else if (d.type === 'note' || d.type === 'convo') sub = fmtD(d.t);
  tip.innerHTML = `<b>${esc(d.label)}</b><span class="muted">${TYPES[d.type].label}</span> · ${sub}`;
  placeTip(x, y);
}

function findBucketAt(buckets, t, step) {
  if (!buckets || !buckets.length) return null;
  const stepMs = (step === 'week' ? 7 : 1) * DAY;
  for (const b of buckets) {
    const t0 = Date.parse(b.d + 'T00:00:00Z');
    if (t >= t0 && t < t0 + stepMs) return b;
  }
  return null;
}

function fmtHM(ms) {
  return new Date(ms).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' });
}

function showCrosshairTip(x, y, hourBlock) {
  const sm = stripMetrics();
  const inStrip = y >= sm.topY - 12 && y <= sm.pinTopY + sm.pinH + 14;
  if (!inStrip && !hourBlock) { tip.hidden = true; return; }
  const t = tOf(x);
  const spanDays = (S.t1 - S.t0) / DAY;
  if (spanDays <= HOUR_SPAN_DAYS && S.hours) {
    if (hourBlock) {
      const ln = LANES.find(l => l.key === hourBlock.lane);
      const laneName = I18N.t('tl.lane.' + ln.key);
      const timeStr = hourBlock.allday ? I18N.t('tl.all_day') : `${fmtHM(hourBlock.t0)}–${fmtHM(hourBlock.t1)}`;
      let detail = hourBlock.n > 1 ? I18N.t('tl.unit.' + ln.key, { n: hourBlock.n }) : (hourBlock.label || laneName);
      if (hourBlock.avail && hourBlock.avail !== 'busy') detail += ` (${I18N.t('tl.avail.' + hourBlock.avail)})`;
      if (hourBlock.lane === 'code' && (hourBlock.human || hourBlock.agent)) {
        const bits = [];
        if (hourBlock.human) bits.push(I18N.t('tl.human', { n: hourBlock.human }));
        if (hourBlock.agent) bits.push(I18N.t('tl.agent', { n: hourBlock.agent }));
        detail = I18N.t('tl.commits', { n: hourBlock.n, who: bits.join(' · ') });
      }
      tip.innerHTML = `<b>${esc(laneName)} · ${esc(timeStr)}</b>
        <div>${esc(detail)}</div>
        ${hourBlock.n > 1 && hourBlock.label ? `<small class="muted">${esc(hourBlock.label)}</small>` : ''}
        ${hourBlock.eid ? `<small class="muted">${esc(I18N.t('tl.click_details'))}</small>` : ''}
        ${TimelineExtras.chainHtml(hourBlock)}`;
      placeTip(x, Math.min(y, sm.topY - 44));  // above the arcs
      return;
    }
    tip.innerHTML = `<b>${fmtD(toD(t))} · ${fmtHM(t)}</b>${TimelineExtras.uncoveredHtml(sm, y, t) || `<span class="muted">${esc(I18N.t('tl.gap'))}</span>`}`;
    placeTip(x, y);
    return;
  }
  const b = findBucketAt(S.density.buckets, t, S.density.step);
  const rows = [];
  if (b) {
    for (const ln of sm.lanes) {
      if (b[ln.key]) {
        rows.push(`<div class="tip-row"><i class="tip-dot c-${ln.color}"></i><span>${esc(I18N.t('tl.lane.' + ln.key))}</span><span>${b[ln.key].toLocaleString(I18N.locale())}</span></div>`);
      }
    }
  }
  for (const p of S.pinned) {
    const pb = findBucketAt(p.buckets, t, p.step || S.density.step);
    if (pb && pb.total) {
      rows.push(`<div class="tip-row"><i class="tip-dot c-${p.color}"></i><span>${esc(p.name)}</span><span>${pb.total.toLocaleString(I18N.locale())}</span></div>`);
    }
  }
  const uncovered = TimelineExtras.uncoveredHtml(sm, y, t);
  const head = b
    ? (S.density.step === 'week' ? I18N.t('tl.week_of', { date: fmtD(b.d) }) : fmtD(b.d))
    : fmtD(toD(t));
  tip.innerHTML = `<b>${esc(head)}</b>${rows.length ? `<div class="tip-rows">${rows.join('')}</div>` : uncovered ? '' : `<span class="muted">${esc(I18N.t('tl.no_records'))}</span>`}${uncovered}`;
  placeTip(x, y);
}

// ------------------------------------------------------------------ kişi iğneleme (iz şeridi)
function renderPinnedBar() {
  const bar = $('#pinned-bar');
  if (!bar) return;
  if (!S.pinned.length) { bar.hidden = true; bar.innerHTML = ''; return; }
  bar.hidden = false;
  bar.innerHTML = S.pinned.map(p => `<span class="pin-chip">
    <i class="tip-dot c-${p.color}"></i>
    <button type="button" data-open-pin="${p.id}">${esc(p.name)}</button>
    <button type="button" data-unpin="${p.id}" aria-label="İğneyi kaldır">×</button>
  </span>`).join('');
}

$('#pinned-bar')?.addEventListener('click', e => {
  const unpin = e.target.closest('[data-unpin]');
  if (unpin) { togglePin(unpin.dataset.unpin, ''); return; }
  const open = e.target.closest('[data-open-pin]');
  if (open) openPerson(open.dataset.openPin);
});

async function togglePin(cid, name) {
  const idx = S.pinned.findIndex(p => p.id === cid);
  if (idx >= 0) {
    S.pinned.splice(idx, 1);
    renderPinnedBar();
    sim.alpha(0.3).restart();
    draw();
    return false;
  }
  if (S.pinned.length >= 3) S.pinned.shift();
  const used = new Set(S.pinned.map(p => p.color));
  const color = PIN_COLORS.find(c => !used.has(c)) || PIN_COLORS[0];
  const item = { id: cid, name, color, buckets: [], step: S.density.step };
  S.pinned.push(item);
  renderPinnedBar();
  const span = S.t1 - S.t0;
  try {
    const res = await api(`/api/person-strip?id=${cid}&from=${toD(S.t0 - span)}&to=${toD(S.t1 + span)}`);
    item.buckets = res.buckets || [];
    item.step = res.step || S.density.step;
  } catch (e) { /* yok say */ }
  sim.alpha(0.35).restart();
  draw();
  return true;
}

// ------------------------------------------------------------------ panel
const panel = $('#panel'), pbody = $('#pbody');
function closePanel() { panel.hidden = true; pbody.innerHTML = ''; }
$('#pclose').onclick = () => { S.selected = null; closePanel(); draw(); };
function openPanel(html) { pbody.innerHTML = html; panel.hidden = false; panel.scrollTop = 0; }

function select(d) {
  S.selected = d; draw();
  const id = d.id.split(':')[1];
  if (d.type === 'person') openPerson(id);
  else if (d.type === 'calendar' || d.type === 'note' || d.type === 'convo') openEvent(+id, d.type);
  else if (d.type === 'photos') openPhotos(d);
  else if (d.type === 'chat') openChat(d);
}

function photoGrid(photos) {
  if (!photos.length) return '<div class="empty">Foto yok.</div>';
  return `<div class="grid">${photos.map(p => `<button data-photo="${p.id}" title="${esc(fmtD(p.d))}">` +
    `<img loading="lazy" src="/api/thumb/${p.id}?s=240" alt=""><span class="d">${esc(p.d.slice(2))}</span></button>`).join('')}</div>`;
}

async function openPerson(cid) {
  openPanel('<div class="empty">Yükleniyor…</div>');
  const p = await api(`/api/person/${cid}`);
  cid = p.id;  // birleşmiş bir kimlik bugünkü kişiye çözülür
  const w = p.weeks;
  const isPinned = S.pinned.some(x => x.id === cid);
  openPanel(`
    <div class="kind">Kişi</div>
    <h2>${esc(p.name)}</h2>
    <div class="row"><span class="muted grow">${totalsText(p.totals) || 'kayıt yok'}</span>
      <button type="button" class="pin-btn${isPinned ? ' on' : ''}" data-act="pin">${isPinned ? 'İğneyi kaldır' : 'Çizgiye iğnele'}</button></div>
    ${w.length ? `<div class="row"><span class="muted grow">${fmtD(w[0].d)} – ${fmtD(w[w.length - 1].d)}</span>
      <button class="link" data-act="show">Zaman çizgisinde göster</button></div>` : ''}
    <h3>Zaman içinde (haftalık)</h3><canvas class="spark" id="spark"></canvas>
    <div class="muted"><small>üst: mesaj · alt: foto · tıkla: o haftaya git</small></div>
    <h3>Kaynaklar (${p.aliases.length})</h3>
    ${p.aliases.map(a => `<div class="row"><span class="src">${esc(SRC[a.kind] || a.kind)}</span>
      <span class="grow">${esc(a.name)}</span><small>${esc(a.shown)}</small></div>`).join('')}
    <h3>Bağlar</h3>
    ${p.edges.length ? p.edges.map(edgeHtml).join('') : '<div class="empty">Tek kaynak; bağ yok.</div>'}
    ${p.candidates.length ? `<h3>Olası eşleşmeler (${p.candidates.length})</h3>${p.candidates.map(c => candMini(c, cid)).join('')}` : ''}
    <h3>Elle bağla</h3>
    <div class="linkbox"><input id="linkq" placeholder="Aynı kişi olan kaydı ara…" autocomplete="off"><div id="linkr" class="dropdown" hidden></div></div>
    <h3>Fotoğraflar (${p.photos.length}${p.photos.length >= 240 ? '+' : ''})</h3>${photoGrid(p.photos)}
    <h3>Ortak etkinlikler ve notlar</h3>
    <div class="list">${p.events.length ? p.events.map(e => `<button class="item" data-event="${e.id}" data-kind="${e.kind}" data-d="${e.d}">
      <span class="d">${esc(e.d)}</span><span>${esc(e.title || '(adsız)')}</span></button>`).join('') : '<div class="empty">Yok.</div>'}</div>
    ${p.groups.length ? `<h3>Ortak gruplar</h3>${p.groups.map(g => `<div class="row"><span class="grow">${esc(g.name)}</span><small>${fmtN(g.n)} mesaj</small></div>`).join('')}` : ''}
  `);
  $('.kind', pbody).style.color = S.colors.person;
  drawSpark($('#spark'), w);
  pbody.querySelector('[data-act=show]')?.addEventListener('click', () => {
    zoomTo(w[0].d, w[w.length - 1].d, 14);
  });
  pbody.querySelector('[data-act=pin]')?.addEventListener('click', async e => {
    const pinnedNow = await togglePin(cid, p.name);
    e.currentTarget.classList.toggle('on', pinnedNow);
    e.currentTarget.textContent = pinnedNow ? 'İğneyi kaldır' : 'Çizgiye iğnele';
  });
  wirePanel(cid);
  const lq = $('#linkq'), lr = $('#linkr');
  lq.addEventListener('input', debounce(async () => {
    const q = lq.value.trim();
    if (q.length < 2) { lr.hidden = true; return; }
    const res = (await api(`/api/search?q=${encodeURIComponent(q)}`)).filter(r => r.id !== cid);
    lr.innerHTML = res.length ? res.map(r => `<button data-link="${r.id}"><span>${esc(r.name)}</span><small>${fmtN(r.total)} kayıt</small></button>`).join('')
      : '<div class="empty">&nbsp;Bulunamadı</div>';
    lr.hidden = false;
  }, 150));
  lr.addEventListener('click', async e => {
    const b = e.target.closest('[data-link]');
    if (!b) return;
    if (!confirm(`"${p.name}" ile "${b.querySelector('span').textContent}" aynı kişi olarak bağlansın mı? (Geri alınabilir.)`)) return;
    await post('/api/link', { a: cid, b: b.dataset.link });
    await afterDecision(cid);
  });
}

function edgeHtml(e) {
  const auto = e.via === 'auto';
  return `<div class="edge"><div><span class="src">${esc(SRC[e.a.kind] || e.a.kind)}</span> ${esc(e.a.name)}
    ↔ <span class="src">${esc(SRC[e.b.kind] || e.b.kind)}</span> ${esc(e.b.name)}</div>
    <div class="how"><span class="${auto ? 'via-auto' : 'via-tuna'}">${auto ? 'otomatik' : 'Tuna onayı'}</span>
    <span>${esc(e.method_label)}${e.method !== 'manual' ? ` · %${Math.round(e.confidence * 100)}` : ''}</span>
    ${auto ? `<button class="bad" data-split='${esc(JSON.stringify({ a: e.a, b: e.b }))}'>Ayır</button>`
      : `<button data-undo="${e.decision_id}">Geri al</button>`}</div></div>`;
}

function candMini(c, cid) {
  const other = c.a.person === cid ? c.b : c.a;
  return `<div class="edge"><div><span class="src">${esc(SRC[other.kind] || other.kind)}</span> ${esc(other.name)}
    <small>· ${totalsText(other.totals) || '—'}</small></div>
    <div class="how"><span>${esc(c.method_label)} · %${Math.round(c.confidence * 100)}</span>
    <button class="ok" data-decide="same" data-pair='${esc(JSON.stringify({ a: c.a, b: c.b }))}'>Aynı kişi</button>
    <button class="bad" data-decide="different" data-pair='${esc(JSON.stringify({ a: c.a, b: c.b }))}'>Farklı</button></div></div>`;
}

function wirePanel(cid) {
  pbody.onclick = async e => {
    const t = e.target.closest('button');
    if (!t) return;
    if (t.dataset.photo) return openLightbox(t.dataset.photo);
    if (t.dataset.event) { zoomTo(t.dataset.d, t.dataset.d, 10); return openEvent(+t.dataset.event, t.dataset.kind); }
    if (t.dataset.person) { S.selected = S.nodes.get('p:' + t.dataset.person) || null; draw(); return openPerson(t.dataset.person); }
    if (t.dataset.undo) { await post(`/api/decision/${t.dataset.undo}/undo`, {}); return afterDecision(cid); }
    if (t.dataset.split) {
      const p = JSON.parse(t.dataset.split);
      if (!confirm(`${p.a.name} ↔ ${p.b.name} bağı ayrılsın mı? ("Farklı kişi" kararı yazılır, geri alınabilir.)`)) return;
      await post('/api/decision', { a: p.a, b: p.b, verdict: 'different' }); return afterDecision(cid);
    }
    if (t.dataset.decide) {
      const p = JSON.parse(t.dataset.pair);
      await post('/api/decision', { a: p.a, b: p.b, verdict: t.dataset.decide }); return afterDecision(cid);
    }
  };
}

async function afterDecision(cid) {
  await refreshMeta();
  fetchWindow();
  if (!$('#people').hidden) loadPeople({ jump: false });
  if (cid != null) {
    try { await openPerson(cid); } catch (e) { closePanel(); }
  }
}

function drawSpark(c, weeks) {
  const r = c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  c.width = r.width * dpr; c.height = r.height * dpr;
  const g = c.getContext('2d'); g.scale(dpr, dpr);
  if (!weeks.length) return;
  const t0 = Math.min(toT(S.meta.first), toT(weeks[0].d)), t1 = toT(S.meta.last);
  const X = t => (t - t0) / (t1 - t0) * r.width, mid = r.height * 0.55;
  let mw = 1, mp = 1;
  for (const w of weeks) { mw = Math.max(mw, w.whatsapp || 0); mp = Math.max(mp, w.photo || 0); }
  g.fillStyle = hexA(S.colors.muted, 0.12);
  g.fillRect(X(S.t0), 0, Math.max(2, X(S.t1) - X(S.t0)), r.height);
  const bw = Math.max(1, X(t0 + 7 * DAY) - X(t0));
  for (const w of weeks) {
    const x = X(toT(w.d));
    if (w.whatsapp) { g.fillStyle = S.colors.chat; const h = (w.whatsapp / mw) * (mid - 4); g.fillRect(x, mid - 1 - h, bw, h); }
    if (w.photo) { g.fillStyle = S.colors.photos; const h = (w.photo / mp) * (r.height - mid - 4); g.fillRect(x, mid + 1, bw, h); }
  }
  g.fillStyle = S.colors.line2; g.fillRect(0, mid - .5, r.width, 1);
  c.onclick = e => {
    const t = t0 + e.offsetX / r.width * (t1 - t0);
    zoomTo(toD(t - 3 * DAY), toD(t + 3 * DAY), 10);
  };
}

async function openEvent(id, kind) {
  openPanel('<div class="empty">Yükleniyor…</div>');
  const e = await api(`/api/event/${id}`);
  const time = e.time_quality === 'day' ? 'tüm gün' :
    new Date(e.start_utc).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' }) +
    (e.end_utc ? '–' + new Date(e.end_utc).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' }) : '');
  const KIND_NAME = { note: 'Not', convo: 'Sohbet', calendar: 'Takvim', milestone: 'Dönüm noktası', era: 'Dönem', workout: I18N.t('tl.kind.workout') };
  const dateLine = e.kind === 'era'
    ? `${fmtD(e.local_date)} – ${e.end_date ? fmtD(e.end_date) : 'devam ediyor'}`
    : `${fmtD(e.local_date)}${e.kind === 'milestone' ? '' : ' · ' + esc(time)}`;
  openPanel(`<div class="kind">${esc(e.category ? (CAT_LABEL[e.category] || KIND_NAME[kind] || 'Olay') : (KIND_NAME[kind] || 'Takvim'))}</div>
    <h2>${esc(e.title || '(adsız)')}</h2>
    <div class="row"><span class="muted grow">${dateLine}</span>
      <button class="link" data-zoom-ev="1">${e.kind === 'era' ? 'Bu döneme in' : 'Bu tarihe in'}</button></div>
    ${e.ref ? `<div class="muted">Defter: <code>${esc(e.ref)}</code></div>` : ''}
    ${e.linked_event_id ? `<div class="row"><button type="button" data-open-linked="${e.linked_event_id}">İlgili notu aç: ${esc((e.linked_title || e.ref || 'Not').slice(0, 40))} →</button></div>` : ''}
    ${e.body ? `<h3>İçerik</h3><div>${esc(e.body).replace(/\n/g, '<br>')}</div>` : ''}
    ${e.body_chars > (e.body || '').length ? `<div class="muted">… ilk ${e.body.length.toLocaleString('tr-TR')} karakter; toplam ${e.body_chars.toLocaleString('tr-TR')}. Tamamı için Defter'de <code>read</code>.</div>` : ''}
    ${e.kind === 'milestone' || e.kind === 'era' ? '' : `<h3>Kişiler</h3>${e.people.length ? `<div class="people">${e.people.map(p => `<button data-person="${p.id}">${esc(p.name)}</button>`).join('')}</div>` : '<div class="empty">Yok.</div>'}`}
    ${kind === 'note' || kind === 'convo' || kind === 'milestone' || kind === 'era' ? '' : `<h3>Bu sırada çekilen fotolar (${e.photos.length})</h3>${photoGrid(e.photos)}`}`);
  $('.kind', pbody).style.color = e.category ? catCol(e.category) : S.colors[kind === 'note' ? 'note' : kind === 'convo' ? 'convo' : kind === 'workout' ? 'workout' : 'calendar'];
  wirePanel(null);
  pbody.querySelector('[data-zoom-ev]')?.addEventListener('click', () => {
    if (e.kind === 'era') zoomTo(e.local_date, e.end_date || toD(Date.now()), 7);
    else zoomTo(e.local_date, e.local_date, 10);
  });
  pbody.querySelector('[data-open-linked]')?.addEventListener('click', ev => {
    openEvent(+ev.currentTarget.dataset.openLinked, 'note');
  });
}

async function openPhotos(d) {
  openPanel('<div class="empty">Yükleniyor…</div>');
  const ph = await api(`/api/photos?from=${d.from}&to=${d.to}`);
  const ppl = [...(S.adj.get(d.id) || [])].map(id => S.nodes.get(id)).filter(n => n && n.type === 'person');
  openPanel(`<div class="kind">Fotoğraflar</div><h2>${d.n} foto</h2>
    <div class="row"><span class="muted grow">${d.from === d.to ? fmtD(d.from) : `${fmtD(d.from)} – ${fmtD(d.to)}`}</span>
    <button class="link" data-zoom="1">Bu aralığa in</button></div>
    ${ppl.length ? `<h3>Fotolarda</h3><div class="people">${ppl.map(p => `<button data-person="${p.id.slice(2)}">${esc(p.label)}</button>`).join('')}</div>` : ''}
    <h3>Fotolar${ph.length >= 300 ? ' (ilk 300)' : ''}</h3>${photoGrid(ph)}`);
  $('.kind', pbody).style.color = S.colors.photos;
  wirePanel(null);
  pbody.querySelector('[data-zoom]').addEventListener('click', () => zoomTo(d.from, d.to, 1));
}

function openChat(d) {
  const ppl = [...(S.adj.get(d.id) || [])].map(id => S.nodes.get(id)).filter(Boolean);
  openPanel(`<div class="kind">WhatsApp grubu</div><h2>${esc(d.label)}</h2>
    <div class="muted">${fmtN(d.n)} mesaj (görünen aralıkta)</div>
    <h3>Bu aralıkta görünen üyeler</h3>
    ${ppl.length ? `<div class="people">${ppl.map(p => `<button data-person="${p.id.slice(2)}">${esc(p.label)}</button>`).join('')}</div>` : '<div class="empty">Yok.</div>'}`);
  $('.kind', pbody).style.color = S.colors.chat;
  wirePanel(null);
}

function openLightbox(mid) {
  const lb = $('#lightbox');
  $('img', lb).src = `/api/thumb/${mid}?s=720`;
  lb.hidden = false;
}
$('#lightbox').onclick = () => { $('#lightbox').hidden = true; };

// ------------------------------------------------------------------ kenar çubuğu & sekmeler
const TAB_TITLES = {
  tl: 'Timeline', records: 'Search', notes: 'Brain', mail: 'Mail',
  career: 'Career', finances: 'Finances', fitness: 'Fitness', health: 'Health', connections: 'Connections', people: 'People', todo: 'Todo',
};
const tabTitle = tab => window.I18N ? I18N.t('nav.' + tab) : (TAB_TITLES[tab] || 'Defter');
const FITNESS_SUBTABS = ['nutrition', 'body', 'protocol'];
const FITNESS_SUBTAB_KEY = 'defter.fitnessSubtab';
const HEALTH_SUBTABS = ['conditions', 'bloodwork', 'bp', 'imaging'];
const HEALTH_SUBTAB_KEY = 'defter.healthSubtab';
const CAREER_SUBTABS = ['applications', 'path', 'education'];
const FINANCES_SUBTABS = ['personal', 'bilun'];
let activeTab = 'tl';
let activeCareerSubtab = 'applications';
let activeFinancesSubtab = 'personal';
let activeFitnessSubtab = (() => {
  try {
    const saved = localStorage.getItem(FITNESS_SUBTAB_KEY);
    if (FITNESS_SUBTABS.includes(saved)) return saved;
  } catch {}
  return 'nutrition';
})();
let activeHealthSubtab = (() => {
  try {
    const saved = localStorage.getItem(HEALTH_SUBTAB_KEY);
    if (HEALTH_SUBTABS.includes(saved)) return saved;
  } catch {}
  return 'conditions';
})();
const HASH_TABS = new Set(['#todo', '#records', '#notes', '#mail', '#career', '#finances', '#fitness', '#health', '#connections', '#people']);
const PEOPLE_HASH = /^#people\/(k[0-9a-f]{12})$/;  // '#mx' is the old Matches address
const FITNESS_HASH = /^#fitness\/(nutrition|body|protocol)$/;
const HEALTH_HASH = /^#health\/(conditions|bloodwork|bp|imaging)$/;
const CAREER_HASH = /^#career\/(path|applications|education)$/;
const FINANCES_HASH = /^#finances\/(personal|bilun)$/;
const LEGACY_HEALTH_HASH = /^#fitness\/(health|bp)$/;
const BRAIN_HASH = /^#(?:notes\/(notes|distillations|conversations)|(distillations|conversations))$/;
const BRAIN_CHECK_HASH = /^#notes\/(corrections|decisions)$/;
const RECORD_HASH = /^#(records|notes)\/(\d+)\/([a-f0-9]{24})$/;
const TIMELINE_HASH = /^#(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/;

function tabFromHash(hash) {
  if (hash === '#mx' || PEOPLE_HASH.test(hash)) return 'people';
  if (hash === '#macros' || hash === '#health/protocol' || FITNESS_HASH.test(hash)) return 'fitness';
  if (hash === '#bp' || HEALTH_HASH.test(hash) || LEGACY_HEALTH_HASH.test(hash)) return 'health';
  if (CAREER_HASH.test(hash)) return 'career';
  if (FINANCES_HASH.test(hash)) return 'finances';
  if (BRAIN_HASH.test(hash) || BRAIN_CHECK_HASH.test(hash)) return 'notes';
  if (TIMELINE_HASH.test(hash) || hash === '#tl') return 'tl';
  return hash.match(RECORD_HASH)?.[1] || (HASH_TABS.has(hash) ? hash.slice(1) : 'tl');
}

function setFitnessSubtab(subtab, { updateHash = true } = {}) {
  const target = FITNESS_SUBTABS.includes(subtab) ? subtab : 'nutrition';
  activeFitnessSubtab = target;
  try { localStorage.setItem(FITNESS_SUBTAB_KEY, target); } catch {}
  for (const btn of document.querySelectorAll('[data-fitness-subtab]')) {
    const on = btn.dataset.fitnessSubtab === target;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  }
  for (const panel of document.querySelectorAll('[data-fitness-panel]')) {
    panel.hidden = panel.dataset.fitnessPanel !== target;
  }
  if (updateHash) {
    const nextHash = target === 'nutrition' ? '#fitness' : `#fitness/${target}`;
    if (location.hash !== nextHash) history.replaceState(null, '', nextHash);
  }
  $('#fitness').scrollTop = 0;
  if (target === 'nutrition') loadMacros();
  else if (target === 'body') { loadMacros(); loadProgress(); }
  else if (target === 'protocol') loadProtocol();
}

function setHealthSubtab(subtab, { updateHash = true } = {}) {
  const target = HEALTH_SUBTABS.includes(subtab) ? subtab : 'conditions';
  activeHealthSubtab = target;
  try { localStorage.setItem(HEALTH_SUBTAB_KEY, target); } catch {}
  for (const btn of document.querySelectorAll('[data-health-subtab]')) {
    const on = btn.dataset.healthSubtab === target;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  }
  for (const panel of document.querySelectorAll('[data-health-panel]')) {
    panel.hidden = panel.dataset.healthPanel !== target;
  }
  if (updateHash) {
    const nextHash = target === 'conditions' ? '#health' : `#health/${target}`;
    if (location.hash !== nextHash) history.replaceState(null, '', nextHash);
  }
  $('#health').scrollTop = 0;
  if (target === 'bp') {
    $('#health-status').hidden = $('#health-retry').hidden = true;
    loadBloodPressure();
  } else {
    loadHealth();
  }
}

function setCareerSubtab(subtab) {
  activeCareerSubtab = CAREER_SUBTABS.includes(subtab) ? subtab : 'applications';
  for (const btn of document.querySelectorAll('[data-career-subtab]')) {
    const on = btn.dataset.careerSubtab === activeCareerSubtab;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  }
  for (const panel of document.querySelectorAll('[data-career-panel]')) {
    panel.hidden = panel.dataset.careerPanel !== activeCareerSubtab;
  }
  const nextHash = activeCareerSubtab === 'applications' ? '#career' : `#career/${activeCareerSubtab}`;
  if (location.hash !== nextHash) history.replaceState(null, '', nextHash);
  $('#career').scrollTop = 0;
}

function setFinancesSubtab(subtab) {
  activeFinancesSubtab = FINANCES_SUBTABS.includes(subtab) ? subtab : 'personal';
  for (const btn of document.querySelectorAll('[data-finances-subtab]')) {
    const on = btn.dataset.financesSubtab === activeFinancesSubtab;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  }
  for (const panel of document.querySelectorAll('[data-finances-panel]')) {
    panel.hidden = panel.dataset.financesPanel !== activeFinancesSubtab;
  }
  const nextHash = activeFinancesSubtab === 'personal' ? '#finances' : `#finances/${activeFinancesSubtab}`;
  if (location.hash !== nextHash) history.replaceState(null, '', nextHash);
  $('#finances').scrollTop = 0;
}

for (const btn of document.querySelectorAll('[data-career-subtab]')) {
  btn.addEventListener('click', () => setCareerSubtab(btn.dataset.careerSubtab));
}
for (const btn of document.querySelectorAll('[data-finances-subtab]')) {
  btn.addEventListener('click', () => setFinancesSubtab(btn.dataset.financesSubtab));
}
for (const btn of document.querySelectorAll('[data-fitness-subtab]')) {
  btn.addEventListener('click', () => setFitnessSubtab(btn.dataset.fitnessSubtab));
}
for (const btn of document.querySelectorAll('[data-health-subtab]')) {
  btn.addEventListener('click', () => setHealthSubtab(btn.dataset.healthSubtab));
}

function setMenuOpen(open) {
  const sb = $('#sidebar');
  const bd = $('#sidebar-backdrop');
  const btn = $('#menu-toggle');
  if (!sb) return;
  sb.classList.toggle('open', open);
  if (bd) bd.hidden = !open;
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

if ($('#menu-toggle')) $('#menu-toggle').addEventListener('click', () => setMenuOpen(!$('#sidebar').classList.contains('open')));
if ($('#menu-close')) $('#menu-close').addEventListener('click', () => setMenuOpen(false));
if ($('#sidebar-backdrop')) $('#sidebar-backdrop').addEventListener('click', () => setMenuOpen(false));

function setTab(tab) {
  if (tab === 'mx') { history.replaceState(null, '', '#mx'); tab = 'people'; }
  activeTab = tab;
  for (const b of document.querySelectorAll('.tabs button')) {
    const active = b.dataset.tab === tab;
    b.classList.toggle('on', active);
    if (active) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  }
  $('#tl').hidden = tab !== 'tl';
  $('#people').hidden = tab !== 'people';
  $('#todo').hidden = tab !== 'todo';
  $('#records').hidden = tab !== 'records';
  $('#notes').hidden = tab !== 'notes';
  $('#mail').hidden = tab !== 'mail';
  $('#career').hidden = tab !== 'career';
  $('#finances').hidden = tab !== 'finances';
  $('#fitness').hidden = tab !== 'fitness';
  $('#health').hidden = tab !== 'health';
  $('#connections').hidden = tab !== 'connections';
  $('#sidebar')?.classList.toggle('tl-active', tab === 'tl');
  const mobTitle = $('#mob-title');
  if (mobTitle) mobTitle.textContent = tabTitle(tab);
  setMenuOpen(false);
  if (tab === 'todo') {
    history.replaceState(null, '', '#todo');
  } else if (tab === 'records') {
    if (location.hash.match(RECORD_HASH)?.[1] !== tab) history.replaceState(null, '', '#records');
  } else if (tab === 'notes') {
    if (location.hash.match(RECORD_HASH)?.[1] !== 'notes' && !BRAIN_HASH.test(location.hash) &&
        !BRAIN_CHECK_HASH.test(location.hash)) {
      history.replaceState(null, '', '#notes');
    }
  } else if (tab === 'mail') {
    history.replaceState(null, '', '#mail');
    loadMail();
  } else if (tab === 'career') {
    setCareerSubtab(location.hash.match(CAREER_HASH)?.[1] || (location.hash === '#career' ? 'applications' : activeCareerSubtab));
    loadCareer();
  } else if (tab === 'finances') {
    setFinancesSubtab(location.hash.match(FINANCES_HASH)?.[1] || (location.hash === '#finances' ? 'personal' : activeFinancesSubtab));
    loadFinances();
  } else if (tab === 'fitness') {
    const m = location.hash.match(FITNESS_HASH);
    const subtab = location.hash === '#macros'
      ? 'nutrition'
      : (location.hash === '#health/protocol' ? 'protocol' : (m?.[1] || activeFitnessSubtab));
    setFitnessSubtab(subtab, { updateHash: true });
  } else if (tab === 'health') {
    const m = location.hash.match(HEALTH_HASH);
    const legacy = location.hash.match(LEGACY_HEALTH_HASH)?.[1];
    const subtab = location.hash === '#bp' || legacy === 'bp'
      ? 'bp'
      : (legacy === 'health' ? 'bloodwork' : (m?.[1] || activeHealthSubtab));
    setHealthSubtab(subtab, { updateHash: true });
  } else if (tab === 'connections') {
    history.replaceState(null, '', '#connections');
    loadConnections();
  } else if (tab === 'people') {
    if (location.hash !== '#mx' && !PEOPLE_HASH.test(location.hash)) history.replaceState(null, '', '#people');
  }
  closePanel(); S.selected = null;
  lastFocusRefresh = Date.now();
  if (tab === 'people') loadPeople();
  if (tab === 'tl') {
    const hadMeta = Boolean(S.meta?.first);
    showTimeline();
    if (hadMeta) refreshTimeline({ silent: true });
  }
  document.dispatchEvent(new CustomEvent('defter:tab', { detail: tab }));
}
for (const b of document.querySelectorAll('.tabs button')) {
  b.onclick = () => {
    if (b.dataset.tab === 'fitness') history.replaceState(null, '', '#fitness');
    if (b.dataset.tab === 'health') history.replaceState(null, '', '#health');
    if (b.dataset.tab === 'people') history.replaceState(null, '', '#people');
    setTab(b.dataset.tab);
    if (b.dataset.tab === 'records' && $('#record-detail').hidden) $('#record-form input[type="search"]').focus();
  };
}
window.addEventListener('hashchange', () => setTab(tabFromHash(location.hash)));

function showTimeline() {
  const range = location.hash.match(TIMELINE_HASH);
  if (!range) history.replaceState(null, '', '#tl');
  if (!S.meta?.first) {
    $('#span').textContent = S.meta ? 'Veri yok.' : '';
    return;
  }
  const end = toT(S.meta.last) + 7 * DAY;
  resize();
  if (range) setView(toT(range[1]), toT(range[2]), false);
  else setView(S.t0 || end - 365 * DAY, S.t0 ? S.t1 : end, false);
}

function buildFilters() {
  $('#filters').innerHTML = Object.entries(TYPES).map(([k, t]) =>
    `<button class="chip${S.hidden.has(k) ? '' : ' on'}" data-type="${k}"><i data-c="${t.color}"></i>${window.I18N ? I18N.t('type.' + k) : t.label}</button>`).join('');
  for (const i of document.querySelectorAll('#filters i')) i.style.background = css(i.dataset.c);
  $('#filters').onclick = e => {
    const b = e.target.closest('[data-type]');
    if (!b) return;
    const k = b.dataset.type;
    if (S.hidden.has(k)) S.hidden.delete(k); else S.hidden.add(k);
    b.classList.toggle('on', !S.hidden.has(k));
    if (k === 'era' || k === 'milestone') draw(); else fetchWindow();
  };
}

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

const qi = $('#q'), sr = $('#sr');
let srItems = [];
qi.addEventListener('input', debounce(async () => {
  const q = qi.value.trim();
  srItems = [];
  const m = q.match(/^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?$/);
  if (m) {
    const y = +m[1], mo = m[2] ? +m[2] - 1 : null, d = m[3] ? +m[3] : null;
    let a, b;
    if (d) { a = b = toD(Date.UTC(y, mo, d)); }
    else if (mo != null) { a = toD(Date.UTC(y, mo, 1)); b = toD(Date.UTC(y, mo + 1, 0)); }
    else { a = `${y}-01-01`; b = `${y}-12-31`; }
    srItems.push({ label: `Tarihe git: ${d ? fmtD(a) : mo != null ? MONTHS[mo] + ' ' + y : y}`, go: () => zoomTo(a, b, d ? 3 : 0) });
  }
  if (q.length >= 2 && !m) {
    for (const r of await api(`/api/search?q=${encodeURIComponent(q)}`)) {
      srItems.push({ label: r.name, sub: `${fmtN(r.total)} kayıt`, go: () => { setTab('tl'); openPerson(r.id); } });
    }
  }
  sr.innerHTML = srItems.map((it, i) => `<button data-i="${i}" class="${i ? '' : 'on'}"><span>${esc(it.label)}</span><small>${esc(it.sub || '')}</small></button>`).join('');
  sr.hidden = !srItems.length;
}, 140));
qi.addEventListener('keydown', e => {
  if (e.key === 'Enter' && srItems[0]) { srItems[0].go(); sr.hidden = true; qi.blur(); }
  if (e.key === 'Escape') { sr.hidden = true; qi.blur(); }
});
sr.addEventListener('click', e => {
  const b = e.target.closest('[data-i]');
  if (b) { srItems[+b.dataset.i].go(); sr.hidden = true; }
});
document.addEventListener('click', e => { if (!e.target.closest('.search')) sr.hidden = true; });

async function refreshMeta() {
  S.meta = await api('/api/meta');
  const badge = $('#badge');
  badge.textContent = S.meta.pending_matches;
  badge.hidden = !S.meta.pending_matches;
  $('#synth').hidden = !S.meta.synthetic;
}

async function refreshTimeline({ silent = false } = {}) {
  if (S.scrubbing) return;
  const prevLast = S.meta?.last;
  try {
    await refreshMeta();
  } catch (e) {
    if (!silent) throw e;
    return;
  }
  if ($('#tl').hidden) return;
  if (!S.meta?.first) {
    $('#span').textContent = I18N.t('tl.no_data');
    return;
  }
  const newEnd = toT(S.meta.last) + 7 * DAY;
  if (!S.t0) {
    showTimeline();
    return;
  }
  const oldEnd = prevLast ? toT(prevLast) + 7 * DAY : newEnd;
  const delta = newEnd - oldEnd;
  clearTimeout(fetchTimer);
  if (delta > 0 && Math.abs(S.t1 - oldEnd) <= 14 * DAY) {
    setView(S.t0 + delta, S.t1 + delta, true);
  } else {
    fetchWindow().catch(() => {});
    draw();
  }
  if (typeof TimelineExtras !== 'undefined' && TimelineExtras.refreshOverview) {
    TimelineExtras.refreshOverview();
  }
}

const FOCUS_REFRESH_MS = 5000;
let lastFocusRefresh = Date.now();
function refreshActiveTab() {
  if (document.hidden) return;
  const now = Date.now();
  if (now - lastFocusRefresh < FOCUS_REFRESH_MS) return;
  lastFocusRefresh = now;
  if (activeTab === 'todo') return;  // todo.js owns its own live poll + focus sync
  if (activeTab === 'tl') {
    refreshTimeline({ silent: true });
  } else if (activeTab === 'fitness') {
    if (activeFitnessSubtab === 'nutrition') loadMacros({ silent: true });
    else if (activeFitnessSubtab === 'body') { loadMacros({ silent: true }); loadProgress({ silent: true }); }
    else if (activeFitnessSubtab === 'protocol') loadProtocol({ silent: true });
  } else if (activeTab === 'health') {
    if (activeHealthSubtab === 'bp') loadBloodPressure({ silent: true });
    else loadHealth({ silent: true });
  } else if (activeTab === 'finances') {
    loadFinances({ silent: true });
  } else if (activeTab === 'career') {
    loadCareer({ silent: true });
  } else if (activeTab === 'connections') {
    loadConnections(false);
  } else if (activeTab === 'people') {
    loadPeople({ jump: false });
  } else if (activeTab === 'mail') {
    loadMail({ silent: true });
  } else if (activeTab === 'notes' || activeTab === 'records') {
    document.dispatchEvent(new CustomEvent('defter:focus', { detail: activeTab }));
  }
}

// ------------------------------------------------------------------ başlangıç
document.addEventListener('DOMContentLoaded', async function init() {
  if (window.I18N) I18N.apply();
  loadColors();
  buildFilters();
  const tab = tabFromHash(location.hash);
  setTab(tab);
  if (tab !== 'connections') loadConnectionsCount();
  await refreshMeta();
  if (!$('#tl').hidden) showTimeline();
  window.addEventListener('resize', () => { if (!$('#tl').hidden) resize(); });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshActiveTab();
  });
  window.addEventListener('focus', refreshActiveTab);
  window.addEventListener('defter:lang', () => {
    buildFilters();
    const mobTitle = $('#mob-title');
    if (mobTitle) mobTitle.textContent = tabTitle(activeTab);
    if (!$('#tl').hidden && S.meta && !S.meta.first) $('#span').textContent = I18N.t('tl.no_data');
  });
});

async function loadConnectionsCount() {
  try {
    const data = await api('/api/connections');
    const s = data.summary || {};
    const badge = $('#conn-badge');
    if (badge && s.total_sources) {
      badge.textContent = `${s.connected}/${s.total_sources}`;
      badge.hidden = false;
    }
  } catch (e) { /* yok say */ }
}
