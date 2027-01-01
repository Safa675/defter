'use strict';

/* The todo page: a card for each list, in which every line is editable in place and saved by itself.
   The lists are lines of one Markdown file, and each `# ` title starts a new one (see defter/site/todo.py); todo-model.js knows how to read and combine them. */
(() => {
  const M = TodoModel;
  const page = $('#todo'), board = $('#todo-cards'), statusEl = $('#todo-status'), noticeEl = $('#todo-notice');
  const undoBtn = $('#todo-undo'), redoBtn = $('#todo-redo'), tools = $('#todo-tools'), failEl = $('#todo-fail');
  const DONE_KEY = 'defter.todoDoneOpen', UNSAVED_KEY = 'defter.todoUnsaved';
  const POLL_MS = 3000, TYPING_MS = 700, CHANGE_MS = 200, HISTORY = 200;
  const URL_RE = /https?:\/\/[^\s<>"]+/g, DATE_RE = /\d{4}-\d{2}-\d{2}/g;
  const PLAIN = (() => { const d = document.createElement('div');
    try { d.contentEditable = 'plaintext-only'; } catch {} return d.contentEditable === 'plaintext-only' ? 'plaintext-only' : 'true'; })();
  const t = (key, vars) => I18N.t('todo.' + key, vars);

  let lines = null;        // what the page shows
  let base = null;         // the version of the file it started from
  let sha = '', edited = '';
  let saving = false, failed = 0, signedOut = false, loading = null;
  let lost = [];           // saves that got no answer: the file may hold any of them
  let timer = null, pollTimer = null;
  let past = [], future = [], typing = null;
  let doneOpen = true;     // completed items are shown
  try { doneOpen = localStorage.getItem(DONE_KEY) !== '0'; } catch {}
  let pointerDown = false, dragging = false, composing = false;
  const rows = new Map();  // line id -> its element
  const cards = new Map(); // id of a list's title (null: no title) -> its card

  const dirty = () => lines !== null && M.toBody(lines) !== M.toBody(base);
  const active = () => !page.hidden && document.visibilityState === 'visible';
  const pause = ms => new Promise(done => setTimeout(done, ms));
  /** The list must not shift under a finger, nor a word change while the keyboard is composing it. */
  const idle = async () => { while (pointerDown || dragging || composing) await pause(60); };

  // ---------------------------------------------------------------- caret
  const textOf = node => node instanceof Element ? node.closest('.todo-text') : node?.parentElement?.closest('.todo-text');
  const idOf = el => Number(el.closest('[data-line]').dataset.line);
  const plain = el => el.textContent.replace(/[\n\r]+/g, ' ').replace(/\u00a0/g, ' ');

  function caret() {
    const el = textOf(document.activeElement), sel = getSelection();
    if (!el || !sel.rangeCount || !el.contains(sel.anchorNode)) return null;
    const range = sel.getRangeAt(0), before = document.createRange();
    before.selectNodeContents(el);
    before.setEnd(range.startContainer, range.startOffset);
    const start = before.toString().length;
    return { el, id: idOf(el), start, end: start + range.toString().length };
  }

  function putCaret(el, at) {
    if (document.activeElement !== el) el.focus({ preventScroll: true });
    let left = at === 'end' ? Infinity : at, node = null, last = null;
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while ((node = walk.nextNode())) {
      last = node;
      if (left <= node.data.length) break;
      left -= node.data.length;
    }
    const range = document.createRange();
    if (last) range.setStart(last, Math.min(left, last.data.length));
    else range.setStart(el, 0);
    range.collapse(true);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  }

  function focusLine(id, at = 'end') {
    const el = rows.get(id)?.querySelector('.todo-text');
    if (!el) return;
    putCaret(el, at);
    el.scrollIntoView({ block: 'nearest' });
  }

  // ---------------------------------------------------------------- drawing
  /** Links and dates are marked up, but the text stays exactly what is typed. */
  function decorate(el, text) {
    const parts = [];
    for (const m of text.matchAll(URL_RE)) {
      const url = m[0].replace(/[.,;:!?)\]]+$/, '');
      const a = document.createElement('a');
      a.href = a.textContent = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      parts.push([m.index, url.length, a]);
    }
    for (const m of text.matchAll(DATE_RE)) {
      if (parts.some(([at, size]) => m.index < at + size && m.index + 10 > at)) continue;
      const date = document.createElement('span');
      date.className = 'todo-date';
      date.textContent = m[0];
      parts.push([m.index, 10, date]);
    }
    const out = [];
    let from = 0;
    for (const [at, size, node] of parts.sort((a, b) => a[0] - b[0])) {
      out.push(text.slice(from, at), node);
      from = at + size;
    }
    el.replaceChildren(...[...out, text.slice(from)].filter(x => x !== ''));
    el.dataset.drawn = text;
  }

  function textBox(label) {
    const el = document.createElement('div');
    el.className = 'todo-text';
    el.contentEditable = PLAIN;
    el.spellcheck = false;
    el.setAttribute('role', 'textbox');
    el.setAttribute('aria-label', label);
    return el;
  }

  function button(cls, label, text = '') {
    const el = document.createElement('button');
    el.type = 'button';
    el.className = cls;
    el.setAttribute('aria-label', label);
    el.title = label;
    el.textContent = text;
    return el;
  }

  function build(row, kind) {
    row.dataset.kind = kind;
    row.className = `todo-row is-${kind}`;
    const text = textBox(t(kind === 'heading' ? 'heading_label' : 'item_label')), remove = button('todo-remove', t('remove'), '×');
    if (kind === 'heading') return row.replaceChildren(text, remove, button('todo-add-here', t('add_here'), '+'));
    const grip = button('todo-grip', t('move'));
    grip.tabIndex = -1;
    if (kind !== 'task') return row.replaceChildren(grip, text, remove);
    const tick = document.createElement('label'), box = document.createElement('input');
    tick.className = 'todo-tick';
    box.type = 'checkbox';
    tick.append(box);
    row.replaceChildren(grip, tick, text, remove);
  }

  function rowFor(line, p) {
    let row = rows.get(line.id);
    if (!row) {
      row = document.createElement('div');
      row.dataset.line = line.id;
      rows.set(line.id, row);
    }
    if (row.dataset.kind !== p.kind) build(row, p.kind);
    row.classList.toggle('is-done', Boolean(p.done));
    row.dataset.depth = Math.min(3, Math.floor(p.indent / 2));
    const el = row.querySelector('.todo-text'), box = row.querySelector('.todo-tick input');
    if (box) {
      box.checked = p.done;
      box.setAttribute('aria-label', p.text || t('item_label'));
    }
    if (plain(el) !== p.text || (el.dataset.drawn !== p.text && el !== document.activeElement)) decorate(el, p.text);
    return row;
  }

  const cardOf = el => [...cards.values()].find(c => c.el.contains(el));

  function cardFor(id) {
    if (cards.has(id)) return cards.get(id);
    const make = (tag, cls) => Object.assign(document.createElement(tag), { className: cls });
    const c = { id, el: make('article', 'todo-card'), name: textBox(t('title_label')), open: make('div', 'todo-list'),
      done: make('div', 'todo-list'), box: make('details', 'todo-done'), count: document.createElement('summary') };
    const title = make('h1', 'todo-title'), adds = make('div', 'todo-adds');
    title.append(c.name);
    for (const [cls, key] of [['todo-add', 'add'], ['todo-add-heading', 'add_heading']]) {
      const el = make('button', cls), plus = document.createElement('span');
      el.type = 'button';
      plus.textContent = '+';
      plus.setAttribute('aria-hidden', 'true');
      el.append(plus, ` ${key === 'add' ? t('add') : t('add_heading')}`);
      adds.append(el);
    }
    c.box.open = doneOpen;
    c.box.append(c.count, c.done);
    c.el.append(title, c.open, adds, c.box);
    cards.set(id, c);
    return c;
  }

  function place(list, wanted) {
    const keep = new Set(wanted);
    for (const el of [...list.children]) if (!keep.has(el)) el.remove();
    wanted.forEach((el, i) => { if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null); });
  }

  function render() {
    const kinds = M.read(lines), at = caret(), focused = document.activeElement;
    const drawn = M.lists(lines).map(({ id, from, to }) => {
      const c = cardFor(id), open = [], done = [];
      for (let i = from; i < to; i++) {
        if (kinds[i].kind !== 'blank' && kinds[i].kind !== 'title') (kinds[i].done ? done : open).push(rowFor(lines[i], kinds[i]));
      }
      const name = id === null ? t('title') : kinds[from].text;
      c.name.contentEditable = id === null ? 'false' : PLAIN;
      c.name.dataset.line = id ?? -1;
      const retyping = c.name === document.activeElement && !plain(c.name).trim();
      if (plain(c.name) !== name && !retyping) c.name.textContent = name;
      c.box.hidden = !done.length;
      c.count.textContent = t(done.length === 1 ? 'done_one' : 'done_many', { n: done.length });
      return { c, open, done };
    });
    place(board, drawn.map(({ c }) => c.el));
    for (const { c, open, done } of drawn) { place(c.open, open); place(c.done, done); }
    const shown = new Set(drawn.map(({ c }) => c)), live = new Set(drawn.flatMap(({ open, done }) => [...open, ...done]));
    for (const [id, c] of cards) if (!shown.has(c)) cards.delete(id);
    for (const [id, row] of rows) if (!live.has(row)) { row.remove(); rows.delete(id); }
    undoBtn.disabled = !past.length;
    redoBtn.disabled = !future.length;
    board.hidden = tools.hidden = false;
    failEl.hidden = true;
    // Moving an element drops its focus, and new text drops the caret.
    if (at && at.el.isConnected) {
      const size = plain(at.el).length, now = caret();
      if (!now || now.el !== at.el || now.start !== Math.min(at.start, size)) putCaret(at.el, Math.min(at.start, size));
    } else if (focused !== document.activeElement && focused.isConnected && board.contains(focused)) focused.focus({ preventScroll: true });
    showStatus();
  }

  function showStatus() {
    statusEl.classList.toggle('is-bad', failed > 1 || signedOut);
    if (signedOut) statusEl.textContent = t('signed_out');
    else if (failed > 1) statusEl.textContent = t('failed');
    else if (saving || dirty()) statusEl.textContent = t('saving');
    else if (edited) {
      const when = new Date(edited), time = when.toLocaleTimeString(I18N.locale(), { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
      const today = when.toDateString() === new Date().toDateString();
      statusEl.textContent = t('saved', { when: today ? time : `${I18N.fmtShortDate(when.getTime() - when.getTimezoneOffset() * 6e4)}, ${time}` });
    } else statusEl.textContent = '';
  }

  let noticeTimer = null;
  function notice(text) {
    clearTimeout(noticeTimer);
    noticeEl.textContent = text;
    noticeEl.hidden = !text;
    if (text) noticeTimer = setTimeout(() => notice(''), 20000);
  }

  // ---------------------------------------------------------------- changing the list
  function remember() {
    past.push(lines);
    if (past.length > HISTORY) past.shift();
    future = [];
  }

  /** One step the owner can undo. `make` returns the new lines. */
  function change(make) {
    const next = make(lines);
    if (next === lines) return;
    remember();
    typing = null;
    lines = next;
    notice('');
    render();
    later(CHANGE_MS);
  }

  function step(from, to) {
    if (!from.length) return;
    to.push(lines);
    const before = new Map(lines.map(l => [l.id, l.raw])), inCard = Boolean(textOf(document.activeElement));
    lines = from.pop();
    typing = null;
    render();
    const touched = lines.find(l => before.get(l.id) !== l.raw);
    if (inCard && touched) focusLine(touched.id);
    later(CHANGE_MS);
  }
  const undo = () => step(past, future), redo = () => step(future, past);

  const index = id => M.indexOf(lines, id);
  const kindAt = id => M.read(lines)[index(id)];
  const set = (id, raw) => l => l.map(x => x.id === id ? { ...x, raw, touched: true } : x);
  const insert = (at, ...added) => l => [...l.slice(0, at), ...added, ...l.slice(at)];
  const newItem = (text = '', indent = '') => { const l = M.line(`${indent}- [ ] `, { touched: true }); l.raw = M.withText(l.raw, text); return l; };
  const indentOf = id => lines[index(id)].raw.match(/^\s*/)[0];

  function addItem(at, text = '', indent = '') {
    const item = newItem(text, indent);
    change(insert(at, item));
    focusLine(item.id, 0);
  }

  /** Where a new line goes at the end of a list: after its last line that is not blank. */
  function endOf(c) {
    const { from, to } = M.lists(lines).find(l => l.id === c.id);
    return from + M.lastFilled(lines.slice(from, to));
  }

  function addAtEnd(c) {
    const at = endOf(c), onlyTitle = M.read(lines)[at - 1]?.kind === 'title';
    const item = newItem();
    change(insert(at, ...(onlyTitle ? [M.line('', { pad: item.id })] : []), item));
    focusLine(item.id, 0);
  }

  function addHeading(c) {
    const at = endOf(c), heading = M.line('## ', { touched: true });
    change(insert(at, M.line('', { pad: heading.id }), heading));
    focusLine(heading.id, 0);
  }

  const removeLine = id => l => l.filter(x => x.id !== id && x.pad !== id);

  /** An item left empty disappears, so the page shows only what is in the file. */
  function sweep() {
    if (!lines || !document.hasFocus()) return;
    const el = textOf(document.activeElement), keep = el ? idOf(el) : null;
    const empty = lines.filter(l => l.id !== keep && M.draft(l)).map(l => l.id);
    if (!empty.length) return;
    lines = empty.reduce((l, id) => removeLine(id)(l), lines);
    render();
    if (dirty()) later(CHANGE_MS);
  }

  const visible = () => [...board.querySelectorAll('.todo-text')].filter(el => !el.closest('.todo-done:not([open])'))
    .filter(el => el.isContentEditable);
  function neighbour(el, step) {
    const all = visible();
    return all[all.indexOf(el) + step] || null;
  }

  function enter(el, start, end) {
    const id = idOf(el), p = kindAt(id), text = plain(el), at = index(id);
    if (p.done || p.code) return;
    if (p.kind === 'title') {
      const next = neighbour(el, 1);
      return next && cardOf(next) === cardOf(el) ? putCaret(next, 0) : addAtEnd(cardOf(el));
    }
    if (p.kind === 'heading') return addItem(at + 1);
    const indent = p.kind === 'task' ? indentOf(id) : '';
    if (start === 0 && end === 0 && text) return change(insert(at, newItem('', indent)));
    const item = newItem(text.slice(end), indent);
    change(l => insert(at + 1, item)(set(id, M.withText(lines[at].raw, text.slice(0, start)))(l)));
    focusLine(item.id, 0);
  }

  function backspaceAtStart(el) {
    const id = idOf(el), p = kindAt(id), text = plain(el), before = neighbour(el, -1);
    if (p.code) return;
    if (p.kind === 'title') {   // a list goes only once it is empty
      const c = cardOf(el);
      if (text || c.open.children.length || c.done.children.length || cards.size < 2) return;
      return change(removeLine(id));
    }
    if (!text) {
      change(removeLine(id));
      if (before) putCaret(before, 'end');
      else if (visible()[0]) putCaret(visible()[0], 0);
      return;
    }
    if (p.kind === 'heading' || p.done || !before) return;
    const intoId = idOf(before), into = kindAt(intoId), had = plain(before);
    if (into.kind === 'heading' || into.kind === 'title' || into.code) return;
    change(l => removeLine(id)(set(intoId, M.withText(lines[index(intoId)].raw, had + text))(l)));
    focusLine(intoId, had.length);
  }

  function deleteAtEnd(el) {
    const next = neighbour(el, 1), p = kindAt(idOf(el));
    if (!next || p.done || !['task', 'text'].includes(p.kind) || !['task', 'text'].includes(kindAt(idOf(next)).kind) || kindAt(idOf(next)).done) return;
    backspaceAtStart(next);
  }

  function pasteLines(el, raw, start, end) {
    const id = idOf(el), text = plain(el), p = kindAt(id);
    const pasted = raw.split(/\r?\n/).filter(x => x.trim()).map(x => {
      const line = M.parse(x);
      return { done: Boolean(line.done), text: line.kind === 'text' ? line.text.replace(/^[-*+•☐]\s+/, '') : line.text };
    });
    const first = pasted.shift(), indent = p.kind === 'task' ? indentOf(id) : '';
    if (pasted.length) pasted[pasted.length - 1].text += text.slice(end);
    const items = pasted.map(x => { const l = newItem(x.text, indent); l.raw = M.withDone(l.raw, x.done); return l; });
    const at = index(id), head = text.slice(0, start) + first.text + (pasted.length ? '' : text.slice(end));
    change(l => insert(at + 1, ...items)(set(id, M.withText(lines[at].raw, head))(l)));
    const last = items.filter(l => !M.parse(l.raw).done).pop();
    focusLine(last ? last.id : id);
  }

  /** Move an item one visible place up or down in its list (Alt+arrow). */
  function nudge(el, step) {
    const id = idOf(el), all = [...cardOf(el).open.children].map(r => Number(r.dataset.line)), at = all.indexOf(id);
    if (at < 0 || kindAt(id).kind === 'heading') return;
    const own = new Set(lines.slice(index(id), M.blockEnd(lines, index(id))).map(l => l.id)), rest = all.filter(x => !own.has(x));
    moveTo(id, rest, at + step);
  }

  function moveTo(id, rest, to) {
    if (to < 0 || to > rest.length) return;
    change(l => M.move(l, id, to > 0 ? rest[to - 1] : null, rest[0]));
  }

  // ---------------------------------------------------------------- keys and typing
  function type(el) {
    const id = idOf(el), text = plain(el), line = lines[index(id)];
    if (!line) return;
    if (!text && el.firstChild) el.replaceChildren();
    if (M.read(lines)[index(id)].kind === 'title' && !text.trim()) return;   // a title is never saved empty
    const now = Date.now();
    if (!typing || typing.id !== id || now - typing.at > 1200) remember();
    typing = { id, at: now };
    lines = set(id, M.withText(line.raw, text))(lines);
    undoBtn.disabled = false;
    redoBtn.disabled = true;
    later(TYPING_MS);
    showStatus();
  }

  function caretBox() {
    const range = getSelection().getRangeAt(0), box = range.getClientRects()[0];
    return box && box.height ? box : null;
  }

  function vertical(el, step) {
    const next = neighbour(el, step);
    if (!next) return false;
    const box = caretBox(), own = el.getBoundingClientRect(), row = parseFloat(getComputedStyle(el).lineHeight);
    if (box && (step < 0 ? box.top - own.top : own.bottom - box.bottom) > row * 0.7) return false;   // more lines of this item
    const to = next.getBoundingClientRect(), x = box ? box.left : own.left, y = step < 0 ? to.bottom - row / 2 : to.top + row / 2;
    next.scrollIntoView({ block: 'nearest' });
    const spot = document.caretPositionFromPoint?.(x, y), old = spot ? null : document.caretRangeFromPoint?.(x, y);
    const node = spot?.offsetNode || old?.startContainer;
    putCaret(next, 'end');
    if (node && next.contains(node)) getSelection().collapse(node, spot ? spot.offset : old.startOffset);
    return true;
  }

  board.addEventListener('keydown', event => {
    if (event.isComposing || event.keyCode === 229) return;   // a phone keyboard: beforeinput below handles it
    const mod = event.ctrlKey || event.metaKey, key = event.key.toLowerCase(), el = textOf(event.target);
    if (mod && !event.altKey && (key === 'z' || key === 'y')) {
      event.preventDefault();
      return key === 'y' || event.shiftKey ? redo() : undo();
    }
    if (!el) return;
    if (mod && key === 's') return event.preventDefault();
    const at = caret();
    if (!at) return;
    const flat = at.start === at.end, size = plain(el).length;
    let handled = true;
    if (key === 'enter' && !mod) enter(el, at.start, at.end);
    else if (key === 'escape') el.blur();
    else if (event.altKey && !mod && (key === 'arrowup' || key === 'arrowdown')) nudge(el, key === 'arrowup' ? -1 : 1);
    else if (mod || event.altKey || event.shiftKey || !flat) handled = false;
    else if (key === 'backspace' && at.start === 0) backspaceAtStart(el);
    else if (key === 'delete' && at.start === size) deleteAtEnd(el);
    else if (key === 'arrowup') handled = vertical(el, -1);
    else if (key === 'arrowdown') handled = vertical(el, 1);
    else if (key === 'arrowleft' && at.start === 0 && neighbour(el, -1)) putCaret(neighbour(el, -1), 'end');
    else if (key === 'arrowright' && at.start === size && neighbour(el, 1)) putCaret(neighbour(el, 1), 0);
    else handled = false;
    if (handled) event.preventDefault();
  });

  board.addEventListener('beforeinput', event => {
    const el = textOf(event.target), at = caret();
    if (event.inputType === 'historyUndo' || event.inputType === 'historyRedo') {
      event.preventDefault();
      return event.inputType === 'historyUndo' ? undo() : redo();
    }
    if (!el || !at) return;
    if (event.inputType === 'insertParagraph' || event.inputType === 'insertLineBreak') {
      event.preventDefault();
      enter(el, at.start, at.end);
    } else if (event.inputType === 'deleteContentBackward' && at.start === 0 && at.end === 0) {
      event.preventDefault();
      backspaceAtStart(el);
    }
  });
  board.addEventListener('input', event => { const el = textOf(event.target); if (el) type(el); });
  board.addEventListener('compositionstart', () => { composing = true; });
  board.addEventListener('compositionend', () => { composing = false; });

  board.addEventListener('paste', event => {
    const el = textOf(event.target), at = caret(), raw = event.clipboardData?.getData('text/plain') || '';
    if (!el || !at) return;
    const p = kindAt(at.id), many = raw.split(/\r?\n/).filter(x => x.trim()).length > 1;
    if (many && !p.done && (p.kind === 'task' || p.kind === 'text') && !p.code) {
      event.preventDefault();
      pasteLines(el, raw, at.start, at.end);
    } else if (/[\r\n]/.test(raw) || PLAIN !== 'plaintext-only') {
      event.preventDefault();
      document.execCommand('insertText', false, raw.replace(/\s*[\r\n]+\s*/g, ' ').trim());
    }
  });
  board.addEventListener('drop', event => event.preventDefault());

  board.addEventListener('focusout', event => {
    const el = textOf(event.target);
    composing = false;
    if (!el) return;
    setTimeout(async () => {
      await idle();
      if (!document.hasFocus() || document.activeElement === el || !lines) return;
      if (el.closest('.todo-title')) render();
      else if (el.isConnected && el.dataset.drawn !== plain(el)) decorate(el, plain(el));
      sweep();
    }, 0);
  });

  // ---------------------------------------------------------------- mouse and touch
  for (const name of ['pointerup', 'pointercancel']) {
    window.addEventListener(name, () => setTimeout(() => { pointerDown = false; }, 60), true);
  }
  board.addEventListener('pointerdown', event => {
    pointerDown = true;
    const grip = event.target.closest('.todo-grip');
    if (grip) drag(event, grip.closest('.todo-row'));
  });
  // A link opens on the first click; inside the item being edited a click places the caret.
  const linkToOpen = event => {
    const link = event.target.closest?.('.todo-text a');
    return link && (event.ctrlKey || event.metaKey || document.activeElement !== textOf(link)) ? link : null;
  };
  board.addEventListener('mousedown', event => { if (event.button === 0 && linkToOpen(event)) event.preventDefault(); });
  board.addEventListener('click', event => {
    const link = linkToOpen(event);
    if (event.target.closest('.todo-text a')) event.preventDefault();
    if (link) return window.open(link.href, '_blank', 'noopener');
    const row = event.target.closest('.todo-row'), id = row && Number(row.dataset.line);
    if (event.target.closest('.todo-remove')) change(removeLine(id));
    else if (event.target.closest('.todo-add-here')) addItem(index(id) + 1);
    else if (event.target.closest('.todo-add')) addAtEnd(cardOf(event.target));
    else if (event.target.closest('.todo-add-heading')) addHeading(cardOf(event.target));
  });
  board.addEventListener('change', event => {
    const row = event.target.closest('.todo-row');
    if (!row || event.target.type !== 'checkbox') return;
    const id = Number(row.dataset.line), wanted = event.target.checked;
    change(l => l.map(x => x.id === id ? { ...x, raw: M.withDone(x.raw, wanted) } : x));
  });
  undoBtn.addEventListener('click', undo);
  redoBtn.addEventListener('click', redo);

  /** The held item follows the pointer and the others make room; the list itself changes only on release.
      Over another list the item keeps following, and a line shows where it would land there. */
  function drag(event, row) {
    if (event.button || dragging) return;
    event.preventDefault();
    const id = Number(row.dataset.line), home = cardOf(row), all = [...home.open.children], from = all.indexOf(row);
    if (from < 0) return;
    if (textOf(document.activeElement)) document.activeElement.blur();
    const own = new Set(lines.slice(index(id), M.blockEnd(lines, index(id))).map(l => l.id));
    let size = 1;
    while (all[from + size] && own.has(Number(all[from + size].dataset.line))) size++;
    const held = all.slice(from, from + size), boxes = all.map(r => { const b = r.getBoundingClientRect(); return { top: b.top, height: b.height }; });
    const height = held.reduce((sum, _, i) => sum + boxes[from + i].height, 0);
    const startX = event.clientX, startY = event.clientY, startScroll = page.scrollTop;
    let x = startX, y = startY, to = from, frame = 0, away = null;
    dragging = true;
    event.target.setPointerCapture?.(event.pointerId);
    home.open.classList.add('is-dragging');
    held.forEach(r => r.classList.add('is-held'));

    const mark = next => {
      for (const c of cards.values()) c.el.classList.toggle('is-target', c === next?.card);
      for (const r of board.querySelectorAll('.is-before, .is-after')) r.classList.remove('is-before', 'is-after');
      if (next?.before) next.before.classList.add('is-before');
      else if (next?.after) next.after.classList.add('is-after');
      away = next;
    };
    const elsewhere = () => {
      const inside = b => x >= b.left && x <= b.right && y >= b.top && y <= b.bottom;
      const other = [...cards.values()].find(c => c !== home && inside(c.el.getBoundingClientRect()));
      if (!other) return null;
      const there = [...other.open.children], at = there.findIndex(r => { const b = r.getBoundingClientRect(); return y < b.top + b.height / 2; });
      return { card: other, before: at < 0 ? null : there[at], after: at < 0 ? there.at(-1) || null : there[at - 1] || null };
    };
    const update = () => {
      mark(elsewhere());
      const dy = y - startY + page.scrollTop - startScroll, top = boxes[from].top + dy, bottom = top + height;
      to = from;
      if (!away) for (let i = from + size; i < all.length; i++) if (bottom > boxes[i].top + boxes[i].height / 2) to = i - size + 1;
      if (!away) for (let i = from - 1; i >= 0; i--) if (top < boxes[i].top + boxes[i].height / 2) to = i;
      all.forEach((r, i) => {
        const shift = held.includes(r) ? dy : i >= from + size && i - size < to ? -height : i < from && i >= to ? height : 0;
        const aside = away && held.includes(r) ? x - startX : 0;
        r.style.transform = shift || aside ? `translate(${aside}px, ${shift}px)` : '';
      });
    };
    const scroll = () => {
      const box = page.getBoundingClientRect(), up = box.top + 56 - y, down = y - (box.bottom - 56);
      if (up > 0 || down > 0) { page.scrollTop += up > 0 ? -Math.min(14, up / 4) : Math.min(14, down / 4); update(); }
      frame = requestAnimationFrame(scroll);
    };
    const move = e => { if (e.pointerId === event.pointerId) { x = e.clientX; y = e.clientY; update(); } };
    const finish = keep => {
      cancelAnimationFrame(frame);
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', cancel);
      window.removeEventListener('keydown', escape, true);
      const target = away;
      mark(null);
      home.open.classList.remove('is-dragging');
      all.forEach(r => { r.classList.remove('is-held'); r.style.transform = ''; });
      dragging = false;
      if (keep && target) {
        const line = r => r && Number(r.dataset.line), after = target.after ? line(target.after) : target.before ? null : target.card.id;
        change(l => M.move(l, id, after, line(target.before)));
      } else if (keep && to !== from) moveTo(id, all.filter(r => !held.includes(r)).map(r => Number(r.dataset.line)), to);
    };
    const up = e => { if (e.pointerId === event.pointerId) finish(true); };
    const cancel = e => { if (e.pointerId === event.pointerId) finish(false); };
    const escape = e => { if (e.key === 'Escape') { e.preventDefault(); finish(false); } };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', cancel);
    window.addEventListener('keydown', escape, true);
    frame = requestAnimationFrame(scroll);
  }

  // ---------------------------------------------------------------- the file
  async function ask(options, query = '') {
    const response = await fetch('/api/todo' + query, { credentials: 'same-origin', ...options });
    const data = await response.json().catch(() => ({}));
    signedOut = response.status === 401;
    if (!response.ok) throw Object.assign(new Error(data.error || String(response.status)), { code: data.error });
    return data;
  }

  /** Take over the file's current text; what was changed here since the last save stays on top of it. */
  function receive(data) {
    base = lost.find(sent => M.toBody(sent) === data.body) || base;
    lost = [];
    const body = M.toBody(base);
    sha = data.sha256;
    edited = data.edited;
    if (data.body === body) return showStatus();
    const next = M.adopt(base, data.body, lines), before = new Map(base.map(l => [l.id, l.raw])), ours = new Map(lines.map(l => [l.id, l.raw]));
    const merged = M.merge(base, lines, next);
    past = past.map(l => M.merge(base, l, next).lines);
    future = future.map(l => M.merge(base, l, next).lines);
    for (const [old, id] of merged.renamed) {   // keeps the caret in the version being typed here
      const row = rows.get(old);
      rows.delete(old);
      if (row) { row.dataset.line = id; rows.set(id, row); }
      const c = cards.get(old);
      cards.delete(old);
      if (c) { c.id = id; cards.set(id, c); }
      if (typing?.id === old) typing.id = id;
    }
    base = next;
    lines = merged.lines;
    render();
    for (const l of next) if (before.get(l.id) !== l.raw && ours.get(l.id) !== l.raw) flash(l.id);
    if (merged.clashes) notice(t('clash'));
  }

  function flash(id) {
    const row = rows.get(id);
    if (!row) return;
    row.classList.add('is-new');
    setTimeout(() => row.classList.remove('is-new'), 2600);
  }

  function later(ms) {
    clearTimeout(timer);
    timer = setTimeout(save, ms);
  }

  async function save({ leaving = false } = {}) {
    clearTimeout(timer);
    if (saving || !lines) return;
    if (!dirty()) return showStatus();
    saving = true;
    showStatus();
    try {
      for (let round = 0; round < 6 && dirty(); round++) {
        const sent = M.written(lines), body = M.toBody(sent);
        try {
          const saved = await ask({ method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: leaving && body.length < 50000,
            body: JSON.stringify({ body, sha256: sha }) });
          base = sent;
          lost = [];
          if (saved.body !== body) await idle();
          receive(saved);
        } catch (error) {
          if (error.code !== 'changed') { lost.push(sent); throw error; }
          const current = await ask({});
          await idle();
          receive(current);
        }
        if (typing && Date.now() - typing.at < TYPING_MS) break;   // still typing: the next pause saves the rest
      }
      failed = 0;
      forgetUnsaved();
    } catch {
      failed++;
      keepUnsaved();
    } finally {
      saving = false;
    }
    if (dirty()) later(failed ? Math.min(15000, 1000 * 2 ** failed) : TYPING_MS);
    showStatus();
  }

  async function poll() {
    clearTimeout(pollTimer);
    if (!active()) return;
    try {
      if (!lines) await (loading ||= load().finally(() => { loading = null; }));
      else if (!saving && !pointerDown && !dragging && !composing) {
        const known = sha, data = await ask({}, `?sha256=${encodeURIComponent(sha)}`);
        await idle();
        if (!data.same && !saving && sha === known) {
          receive(data);
          if (dirty()) later(CHANGE_MS);
        }
      }
    } catch {   // offline, or the vault is syncing: ask again
      if (lines) showStatus();
    }
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, POLL_MS);
  }

  async function load() {
    let data;
    try {
      data = await ask({});
    } catch (error) {
      if (signedOut) location.href = '/login';
      failEl.textContent = t(error.code === 'missing' ? 'no_vault' : 'load_failed');
      failEl.hidden = false;
      throw error;
    }
    base = M.fromBody(data.body);
    lines = base;
    const kept = unsaved();
    if (kept) {   // typed here earlier and never answered by the server
      base = kept.base.map(raw => M.line(raw));
      lines = kept.lines.map(([raw, at]) => at < 0 ? M.line(raw, { touched: true }) : { ...base[at], raw, touched: raw !== base[at].raw });
      if (data.body === M.toBody(lines)) base = lines;
    }
    receive(data);
    render();
    if (dirty()) later(CHANGE_MS);
    else forgetUnsaved();
  }

  // An edit the server has not taken yet survives closing the page: it stays in this browser until it is saved.
  function keepUnsaved() {
    const at = new Map(base.map((l, i) => [l.id, i]));
    try {
      localStorage.setItem(UNSAVED_KEY, JSON.stringify({ base: base.map(l => l.raw),
        lines: M.written(lines).map(l => [l.raw, at.get(l.id) ?? -1]) }));
    } catch {}
  }
  function forgetUnsaved() { try { localStorage.removeItem(UNSAVED_KEY); } catch {} }
  function unsaved() {
    try {
      const kept = JSON.parse(localStorage.getItem(UNSAVED_KEY));
      return Array.isArray(kept?.base) && Array.isArray(kept?.lines) ? kept : null;
    } catch { return null; }
  }

  function leave() {
    if (!dirty()) return;
    keepUnsaved();
    save({ leaving: true });
  }

  // ---------------------------------------------------------------- start
  board.addEventListener('toggle', event => {   // one setting for all lists; toggle does not bubble
    if (event.target.open === doneOpen) return;
    doneOpen = event.target.open;
    for (const c of cards.values()) c.box.open = doneOpen;
    try { localStorage.setItem(DONE_KEY, doneOpen ? '1' : '0'); } catch {}
  }, true);
  $('#mob-todo').addEventListener('click', () => setTab('todo'));
  document.addEventListener('defter:tab', event => { if (event.detail === 'todo') poll(); });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') leave(); else poll(); });
  window.addEventListener('pagehide', leave);
  window.addEventListener('focus', poll);
  window.addEventListener('online', () => { if (dirty()) save(); });
  window.addEventListener('defter:lang', () => {
    if (!lines) return;
    for (const row of rows.values()) delete row.dataset.kind;   // labels are drawn with the row and the card
    cards.clear();
    render();
  });
})();
