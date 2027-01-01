'use strict';
/* Run by test_todo.py: the todo page's line model, and that combining two versions of the file loses nothing. */
const assert = require('node:assert');
require('../defter/site/static/todo-model.js');
const M = globalThis.TodoModel;

const FILE = '# List\n\n## Dated\n- [ ] `2030-01-02`: first\n- [x] second\n\n\n\n## Shop\n- [ ] milk\n- [ ] eggs (due `2030-02-03`)\n- [ ] bread\n';
const set = (lines, from, to) => lines.map(l => l.raw.includes(from) ? { ...l, raw: to === null ? null : l.raw.replace(from, to), touched: true } : l)
  .filter(l => l.raw !== null);
const add = (lines, after, raw) => { const at = lines.findIndex(l => l.raw.includes(after)) + 1;
  return [...lines.slice(0, at), M.line(raw, { touched: true }), ...lines.slice(at)]; };
function both(change, theirs, file = FILE) {
  const base = M.fromBody(file), mine = change(base), next = M.adopt(base, theirs, mine), merged = M.merge(base, mine, next);
  return { ...merged, body: M.toBody(merged.lines), base, next, mine };
}

// Reading and writing one line.
assert.equal(M.toBody(M.fromBody(FILE)), FILE);
assert.deepEqual(M.read(M.fromBody(FILE)).filter(p => p.kind !== 'blank').map(p => p.kind),
  ['title', 'heading', 'task', 'task', 'heading', 'task', 'task', 'task']);
assert.equal(M.parse('- [ ] `2030-01-02`: first').text, '2030-01-02: first');
assert.equal(M.withText('- [ ] `2030-01-02`: first', '2030-01-05: later'), '- [ ] `2030-01-05`: later');
assert.equal(M.withText('  * [x] a', '2030-01-05 b'), '  * [x] `2030-01-05` b');
assert.equal(M.withText('- [ ] eggs (due `2030-02-03`)', 'egg (due 2030-02-03)'), '- [ ] egg (due `2030-02-03`)');
assert.equal(M.withText('- [ ] a', 'a https://x.example/2030-02-03/b?d=2030-02-03'), '- [ ] a https://x.example/2030-02-03/b?d=2030-02-03');
assert.equal(M.withDone('- [ ] a [x] b', true), '- [x] a [x] b');
assert.deepEqual(M.read(M.fromBody('```\n- [ ] code\n# no\n```\n- [ ] yes')).map(p => p.kind), ['text', 'text', 'text', 'text', 'task']);
assert.equal(M.toBody(add(M.fromBody(FILE), 'milk', '- [ ] ')), FILE, 'an empty new item is not written');

// Every title starts a list of its own.
{
  const two = M.fromBody('# A\n\n## Dated\n- [ ] a\n\n# B\n\n## Dated\n- [ ] b\n'), [a, b] = M.lists(two);
  assert.deepEqual([a.from, a.to, b.from, b.to], [0, 5, 5, two.length]);
  assert.deepEqual([a.id, b.id], [two[0].id, two[5].id]);
  assert.equal(M.toBody(M.move(two, two[3].id, two[8].id)), '# A\n\n## Dated\n\n# B\n\n## Dated\n- [ ] b\n- [ ] a\n');
  assert.deepEqual(M.lists(M.fromBody('- [ ] x\n# A\n')).map(l => [l.id === null, l.from, l.to]), [[true, 0, 1], [false, 1, 3]]);
  assert.equal(M.lists(M.fromBody(''))[0].id, null);
  // A new item there goes under the same heading of the same list.
  const r = both(l => set(l, '] a', '] a!'), '# A\n\n## Dated\n- [ ] a\n\n# B\n\n## Dated\n- [ ] b\n- [ ] agent\n', M.toBody(two));
  assert.equal(r.body, '# A\n\n## Dated\n- [ ] a!\n\n# B\n\n## Dated\n- [ ] b\n- [ ] agent\n');
}

// An item moves with the lines that belong to it.
const nested = M.fromBody('- [ ] a\n  - [ ] a1\n- [ ] b\n');
assert.equal(M.toBody(M.move(nested, nested[0].id, nested[2].id)), '- [ ] b\n- [ ] a\n  - [ ] a1\n');
assert.equal(M.toBody(M.move(nested, nested[2].id, null, nested[0].id)), '- [ ] b\n- [ ] a\n  - [ ] a1\n');

// Different lines changed on the two sides.
let r = both(l => set(l, 'milk', 'oat milk'), FILE.replace('- [ ] bread', '- [x] bread\n- [ ] agent item').replace('- [x] second\n', ''));
assert.equal(r.body, FILE.replace('milk', 'oat milk').replace('- [ ] bread', '- [x] bread\n- [ ] agent item').replace('- [x] second\n', ''));
assert.equal(r.clashes, 0);
// Ticked on one side, reworded on the other.
r = both(l => set(l, 'milk', 'oat milk'), FILE.replace('- [ ] milk', '- [x] milk'));
assert.match(r.body, /- \[x\] oat milk\n/);
assert.equal(r.clashes, 0);
// The same line reworded on both sides stays twice, and the caret can follow the version typed here.
r = both(l => set(l, 'milk', 'milk, two'), FILE.replace('milk', 'milk (agent)'));
assert.match(r.body, /- \[ \] milk, two\n- \[ \] milk \(agent\)\n/);
assert.equal(r.clashes, 1);
assert.equal(r.renamed.size, 1);
// Deleted on one side and reworded on the other: the text stays.
assert.match(both(l => set(l, 'milk', null), FILE.replace('milk', 'milk (agent)')).body, /## Shop\n- \[ \] milk \(agent\)\n/);
assert.match(both(l => set(l, 'milk', 'milk, two'), FILE.replace('- [ ] milk\n', '')).body, /- \[ \] milk, two\n/);
// Deleted here, untouched there: it stays deleted.
assert.equal(both(l => set(l, 'milk', null), FILE.replace('first', 'FIRST')).body, FILE.replace('- [ ] milk\n', '').replace('first', 'FIRST'));
// Their new item goes under its own heading even if the item before it was moved away here.
r = both(l => M.move(l, l[4].id, l[9].id), FILE.replace('- [x] second\n', '- [x] second\n- [ ] agent dated\n'));
assert.match(r.body, /first\n- \[ \] agent dated\n/);
// Our own save whose answer never came is not added a second time.
r = both(l => add(l, 'milk', '- [ ] butter'), FILE.replace('- [ ] milk\n', '- [ ] milk\n- [ ] butter\n'));
assert.equal(r.body.match(/butter/g).length, 1);
// Reordered there, reworded here.
r = both(l => set(l, 'bread', 'rye bread'), FILE.replace('- [ ] milk\n', '').replace('- [ ] bread\n', '- [ ] bread\n- [ ] milk\n'));
assert.match(r.body, /eggs.*\n- \[ \] rye bread\n- \[ \] milk\n$/);
// Undo after their edit: an older state of the page keeps what they added.
{
  const base = M.fromBody(FILE), older = base, mine = set(base, 'milk', 'milk!'), saved = mine;
  const next = M.adopt(saved, M.toBody(mine).replace('- [ ] bread', '- [ ] bread\n- [ ] agent item'), mine);
  assert.equal(M.toBody(M.merge(saved, older, next).lines), FILE.replace('- [ ] bread', '- [ ] bread\n- [ ] agent item'));
}

// Random edits on both sides: every line either side wrote is still there, once, and one-sided changes come out exactly.
let seed = 7;
const rand = n => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return (seed >> 8) % n; };
let word = 0;
function edit(lines, who) {
  let out = lines.slice();
  for (let n = 1 + rand(5); n > 0; n--) {
    const at = rand(out.length), l = out[at], p = l && M.parse(l.raw);
    if (!l || p.kind !== 'task') { out.splice(rand(out.length) + 1, 0, M.line(`- [ ] ${who}${++word} new`, { touched: true })); continue; }
    const what = rand(4);
    if (what === 0) out[at] = { ...l, raw: M.withText(l.raw, `${p.text} ${who}${++word}`), touched: true };
    else if (what === 1) out[at] = { ...l, raw: M.withDone(l.raw, !p.done) };
    else if (what === 2) out.splice(at, 1);
    else { out.splice(at, 1); out.splice(1 + rand(out.length), 0, l); }
  }
  return out;
}
for (let run = 0; run < 4000; run++) {
  const items = Array.from({ length: rand(12) }, (_, i) => `- [${rand(3) ? ' ' : 'x'}] thing number ${i} ${'abcdef'[rand(6)].repeat(4)}`);
  items.splice(rand(items.length + 1), 0, '', ...(run % 2 ? ['# U', '', '## First'] : ['## Second']));
  const base = M.fromBody(['# T', '', '## First', ...items, ''].join('\n'));
  const mine = edit(base, 'mine'), theirs = M.toBody(edit(base, 'their'));
  const next = M.adopt(base, theirs, mine), merged = M.merge(base, mine, next), body = M.toBody(merged.lines), at = `run ${run}`;
  assert.equal(M.toBody(next), theirs, at);
  assert.equal(M.toBody(M.merge(base, base, next).lines), theirs, at);
  assert.equal(M.toBody(M.merge(base, mine, base).lines), M.toBody(mine), at);
  assert.equal(new Set(merged.lines.map(l => l.id)).size, merged.lines.length, at);
  for (const side of [M.toBody(mine), theirs]) for (const w of side.match(/\b(mine|their)\d+/g) || []) {
    assert.ok(body.includes(w), `${at}: ${w} was lost`);
  }
  const kept = new Set(mine.map(l => l.id)), there = new Set(next.map(l => l.id));
  for (const l of base) if (l.raw.trim() && kept.has(l.id) && there.has(l.id)) {
    assert.ok(merged.lines.some(x => x.id === l.id), `${at}: "${l.raw}" was lost`);
  }
  // The combined list is what the page saves next, and saving it settles both sides.
  assert.equal(M.toBody(M.merge(next, merged.lines, M.adopt(next, body, merged.lines)).lines), body, at);
}
console.log('ok');
