'use strict';

/* The todo's lines, without the page: reading a Markdown line, changing one, and combining two versions of the file.
   Every line keeps an id while the page is open, so a move, a rename and an outside edit can be told apart. */
globalThis.TodoModel = (() => {
  const TASK = /^(\s*)([-*+])\s+\[([ xX])\](?:\s+(.*))?$/;
  const HEADING = /^(#{1,6})(?:\s+(.*))?$/;
  const FENCE = /^\s*(```|~~~)/;
  let lastId = 0;
  const line = (raw, more) => ({ id: ++lastId, raw, ...more });

  // Agents write a date as `2030-01-31`. The page shows it without the backticks and puts them back.
  const shown = text => text.replace(/`(\d{4}-\d{2}-\d{2})`/g, '$1');
  function stored(text, before) {
    const marked = new Set(before.match(/`\d{4}-\d{2}-\d{2}`/g) || []);
    return text.replace(/(^|[^\w/=.`-])(\d{4}-\d{2}-\d{2})(?![\w/`-])/g, (all, left, date, at) =>
      (at === 0 && !left) || marked.has(`\`${date}\``) ? `${left}\`${date}\`` : all);
  }

  function parse(raw) {
    if (!raw.trim()) return { kind: 'blank', indent: 0, text: '' };
    let m = raw.match(TASK);
    if (m) return { kind: 'task', indent: m[1].replace(/\t/g, '    ').length, done: m[3] !== ' ', text: shown(m[4] || '') };
    m = raw.match(HEADING);
    if (m) return { kind: 'heading', indent: 0, text: shown(m[2] || '') };
    return { kind: 'text', indent: raw.match(/^\s*/)[0].replace(/\t/g, '    ').length, text: shown(raw.trim()) };
  }

  /** What each line is, in its place: every `# ` line is the title of a list, and nothing in a code block is a task. */
  function read(lines) {
    let fenced = false;
    return lines.map(({ raw }) => {
      const p = parse(raw), fence = FENCE.test(raw);
      if (p.kind === 'blank') return p;
      if (fence || fenced) {
        if (fence) fenced = !fenced;
        return { kind: 'text', indent: 0, text: raw, code: true };
      }
      return /^# /.test(raw) ? { ...p, kind: 'title' } : p;
    });
  }

  function withText(raw, text) {
    const m = raw.match(TASK);
    if (m) return `${m[1]}${m[2]} [${m[3]}] ${stored(text, raw)}`;
    const h = raw.match(HEADING);
    if (h) return `${h[1]} ${stored(text, raw)}`;
    return raw.match(/^\s*/)[0] + stored(text, raw);
  }
  const withDone = (raw, done) => raw.replace(/^(\s*[-*+]\s+\[)[ xX]\]/, `$1${done ? 'x' : ' '}]`);

  // ---------------------------------------------------------------- file text
  const fromBody = body => body.split('\n').map(raw => line(raw));
  /** A new or emptied item is not written until it has text. */
  const draft = l => Boolean(l.touched) && ['task', 'heading'].includes(parse(l.raw).kind) && !parse(l.raw).text.trim();
  function written(lines) {
    const drafts = new Set(lines.filter(draft).map(l => l.id));
    return lines.filter(l => !drafts.has(l.id) && !drafts.has(l.pad));
  }
  const toBody = lines => written(lines).map(l => l.raw).join('\n');

  // ---------------------------------------------------------------- two versions
  const content = raw => { const p = parse(raw); return `${p.kind}:${p.text}`; };

  function likeness(a, b) {
    const x = parse(a), y = parse(b);
    if (x.kind !== y.kind) return 0;
    const pairs = s => { const t = ` ${s.toLowerCase()} `, out = new Map();
      for (let i = 0; i < t.length - 1; i++) out.set(t.slice(i, i + 2), (out.get(t.slice(i, i + 2)) || 0) + 1);
      return out; };
    const p = pairs(x.text), q = pairs(y.text);
    let same = 0, all = 0;
    for (const [k, n] of p) { same += Math.min(n, q.get(k) || 0); all += n; }
    for (const n of q.values()) all += n;
    return 2 * same / all;
  }

  /** For each line of b, the index of the same line in a, or -1: unchanged lines, then moved, then reworded ones. */
  function align(a, b) {
    const of = new Array(b.length).fill(-1), used = new Array(a.length).fill(false);
    const pair = (i, j) => { of[j] = i; used[i] = true; };
    let from = 0, endA = a.length, endB = b.length;
    while (from < endA && from < endB && a[from] === b[from]) { pair(from, from); from++; }
    while (endA > from && endB > from && a[endA - 1] === b[endB - 1]) pair(--endA, --endB);
    const h = endA - from, w = endB - from;
    const best = Array.from({ length: h + 1 }, () => new Uint32Array(w + 1));
    const weight = raw => raw.trim() ? 100 : 1;   // a blank line must not outweigh an item
    for (let i = h - 1; i >= 0; i--) {
      for (let j = w - 1; j >= 0; j--) {
        const raw = a[from + i];
        best[i][j] = Math.max(best[i + 1][j], best[i][j + 1], raw === b[from + j] ? best[i + 1][j + 1] + weight(raw) : 0);
      }
    }
    for (let i = 0, j = 0; i < h && j < w;) {
      if (a[from + i] === b[from + j] && best[i][j] === best[i + 1][j + 1] + weight(a[from + i])) pair(from + i++, from + j++);
      else if (best[i][j] === best[i + 1][j]) i++;
      else j++;
    }
    const freeB = () => b.map((_, j) => j).filter(j => of[j] < 0 && b[j].trim());
    for (const j of freeB()) {
      const i = a.findIndex((raw, k) => !used[k] && raw.trim() && content(raw) === content(b[j]));
      if (i >= 0) pair(i, j);
    }
    // A reworded line is looked for only between the unchanged lines around it.
    const fixed = of.slice();
    const near = [];
    for (const j of freeB()) {
      let lo = -1, hi = a.length;
      for (let k = j - 1; k >= 0; k--) if (fixed[k] >= 0 && a[fixed[k]].trim()) { lo = fixed[k]; break; }
      for (let k = j + 1; k < b.length; k++) if (fixed[k] >= 0 && b[k].trim()) { hi = fixed[k]; break; }
      for (let i = lo + 1; i < hi; i++) {
        if (used[i] || !a[i].trim()) continue;
        const score = likeness(a[i], b[j]);
        if (score >= 0.5) near.push([score, i, j]);
      }
    }
    for (const [, i, j] of near.sort((x, y) => y[0] - x[0])) if (!used[i] && of[j] < 0) pair(i, j);
    return of;
  }

  /** The file's new text as lines that keep the ids of `base`, the version both sides started from. */
  function adopt(base, body, mine = []) {
    const raws = body.split('\n'), of = align(base.map(l => l.raw), raws), was = new Map(base.map(l => [l.id, l.raw]));
    const ids = raws.map((raw, j) => of[j] >= 0 && content(raw) === content(base[of[j]].raw) ? base[of[j]].id : null);
    const taken = new Set(ids);
    // A line written here that is already in the file: our own save, whose answer never came.
    const own = mine.filter(l => l.raw.trim() && l.raw !== was.get(l.id));
    const claim = (j, id) => { if (id !== undefined && !taken.has(id)) { ids[j] = id; taken.add(id); } };
    raws.forEach((raw, j) => { if (ids[j] === null) claim(j, own.find(l => l.raw === raw && !taken.has(l.id))?.id); });
    raws.forEach((raw, j) => { if (ids[j] === null && of[j] >= 0) claim(j, base[of[j]].id); });
    return raws.map((raw, j) => ids[j] === null ? line(raw) : { id: ids[j], raw });
  }

  /** Ids whose order changed between two versions: those outside the longest run that kept its order. */
  function movedIds(base, next) {
    const place = new Map(base.map((l, i) => [l.id, i]));
    const ids = next.filter(l => place.has(l.id)).map(l => l.id);
    const len = [], prev = [];
    let end = -1;
    ids.forEach((id, i) => {
      len[i] = 1; prev[i] = -1;
      for (let k = 0; k < i; k++) if (place.get(ids[k]) < place.get(id) && len[k] >= len[i]) { len[i] = len[k] + 1; prev[i] = k; }
      if (end < 0 || len[i] > len[end]) end = i;
    });
    const kept = new Set();
    for (let i = end; i >= 0; i = prev[i]) kept.add(ids[i]);
    return new Set(ids.filter(id => !kept.has(id)));
  }

  /** One side ticked the item and the other reworded it: both changes fit in one line. */
  function combine(before, mine, theirs) {
    const [b, m, t] = [before, mine, theirs].map(parse);
    if ([b, m, t].some(p => p.kind !== 'task')) return null;
    const done = m.done !== b.done ? m.done : t.done;
    if (m.text === b.text) return withDone(theirs, done);
    return t.text === b.text ? withDone(mine, done) : null;
  }

  const headingBefore = (lines, at) => {
    while (--at >= 0) if (parse(lines[at].raw).kind === 'heading') return lines[at].id;
    return null;
  };

  /** Apply to `mine` what changed from `base` to `next`. Nothing that either side wrote is dropped: a line reworded on
      both sides stays in both versions (`clashes`), and one deleted on one side but reworded on the other stays. */
  function merge(base, mine, next) {
    const same = (a, b) => a.length === b.length && a.every((l, i) => l.id === b[i].id && l.raw === b[i].raw);
    if (same(base, mine)) return { lines: next, clashes: 0, renamed: new Map() };
    if (same(base, next)) return { lines: mine, clashes: 0, renamed: new Map() };
    const was = new Map(base.map(l => [l.id, l.raw])), now = new Map(next.map(l => [l.id, l.raw]));
    const moved = movedIds(base, next), have = new Set(mine.map(l => l.id)), renamed = new Map();
    let clashes = 0, out = [];
    for (const l of mine) {
      const before = was.get(l.id), theirs = now.get(l.id);
      if (before === undefined || theirs === before) out.push(l);
      else if (theirs === undefined) { if (l.raw !== before) out.push(l); }
      else if (l.raw === before) out.push({ id: l.id, raw: theirs });
      else if (theirs === l.raw) out.push(l);
      else {
        const both = combine(before, l.raw, theirs);
        if (both !== null) out.push({ ...l, raw: both });
        else {
          const own = line(l.raw, { touched: l.touched });
          renamed.set(l.id, own.id);
          out.push(own, { id: l.id, raw: theirs });
          clashes++;
        }
      }
    }
    const place = j => {
      const home = headingBefore(next, j), homeKept = home !== null && out.some(l => l.id === home);
      for (let k = j - 1; k >= 0; k--) {
        const at = out.findIndex(l => l.id === next[k].id);
        if (at >= 0 && (!homeKept || next[k].id === home || headingBefore(out, at + 1) === home)) return at + 1;
      }
      return 0;
    };
    next.forEach((l, j) => {
      const at = out.findIndex(o => o.id === l.id);
      if (at >= 0) {
        if (moved.has(l.id)) {
          const [taken] = out.splice(at, 1);
          out.splice(place(j), 0, taken);
        }
      } else if (!was.has(l.id)) out.splice(place(j), 0, l);
      else if (!have.has(l.id) && l.raw !== was.get(l.id)) { out.splice(place(j), 0, l); clashes++; }
    });
    return { lines: out, clashes, renamed };
  }

  // ---------------------------------------------------------------- changing the list
  const indexOf = (lines, id) => lines.findIndex(l => l.id === id);
  /** The end of an item together with the deeper-indented lines that belong to it. */
  function blockEnd(lines, at) {
    const own = parse(lines[at].raw).indent;
    let end = at + 1;
    while (end < lines.length) {
      const p = parse(lines[end].raw);
      if (p.kind === 'blank' || p.kind === 'heading' || p.indent <= own) break;
      end++;
    }
    return end;
  }
  /** Move an item after another line, or before `beforeId` when it becomes the first one. */
  function move(lines, id, afterId, beforeId) {
    const at = indexOf(lines, id), end = blockEnd(lines, at);
    const block = lines.slice(at, end), rest = [...lines.slice(0, at), ...lines.slice(end)];
    const to = afterId != null ? indexOf(rest, afterId) + 1 : indexOf(rest, beforeId);
    if (to < 0) return lines;
    rest.splice(to, 0, ...block);
    return rest;
  }
  /** Where each list starts and ends. Lines above the first title are a list without a name (`id` null). */
  function lists(lines) {
    const kinds = read(lines), out = [];
    kinds.forEach((p, i) => { if (p.kind === 'title') out.push({ id: lines[i].id, from: i }); });
    const top = out.length ? out[0].from : lines.length;
    if (!out.length || kinds.slice(0, top).some(p => p.kind !== 'blank')) out.unshift({ id: null, from: 0 });
    return out.map((list, i) => ({ ...list, to: out[i + 1]?.from ?? lines.length }));
  }
  const lastFilled = lines => { let at = lines.length; while (at > 0 && !lines[at - 1].raw.trim()) at--; return at; };

  return { line, parse, read, withText, withDone, fromBody, toBody, written, draft, adopt, merge, indexOf, blockEnd, move, lists, lastFilled };
})();
