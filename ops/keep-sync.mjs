// Read Keep from a temporary background tab in the signed-in local Chrome profile.
import { spawnSync } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const keep = 'https://keep.google.com/u/0/';
const boardCards = '.IZ65Hb-n0tgWb.RNfche';
const editor = '.IZ65Hb-n0tgWb.oT9UPb';

async function connectChrome() {
  const profile = process.env.DEFTER_CHROME_PROFILE || join(homedir(), '.config/google-chrome');
  const [port, path] = (await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).trim().split('\n');
  if (!/^\d{1,5}$/.test(port) || !/^\/devtools\/browser\/[a-f0-9-]+$/i.test(path)) {
    throw new Error('Chrome did not provide a local DevTools endpoint');
  }
  const socket = new WebSocket('ws://127.0.0.1:' + port + path);
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Chrome is unavailable')), 4500);
    socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
    socket.addEventListener('error', () => {
      clearTimeout(timer);
      reject(new Error('Chrome is unavailable'));
    }, { once: true });
  });
  let nextId = 0;
  const pending = new Map();
  socket.addEventListener('message', ({ data }) => {
    const response = JSON.parse(data);
    if (pending.has(response.id)) pending.get(response.id)(response);
  });
  function send(method, params, sessionId) {
    const id = ++nextId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(method + ' timed out'));
      }, 8000);
      pending.set(id, response => {
        clearTimeout(timer);
        pending.delete(id);
        if (response.error) reject(new Error(method + ' failed'));
        else resolve(response.result);
      });
      socket.send(JSON.stringify({ id, method, params, sessionId }));
    });
  }
  return { send, close: () => socket.close() };
}

async function waitFor(read, description) {
  for (let attempt = 0; attempt < 40; attempt++) {
    const value = await read();
    if (value != null) return value;
    await delay(250);
  }
  throw new Error('Could not read ' + description);
}

async function capture(chrome) {
  const { targetId } = await chrome.send('Target.createTarget', { url: keep + '#home', background: true });
  try {
    const { sessionId } = await chrome.send('Target.attachToTarget', { targetId, flatten: true });
    const page = (method, params) => chrome.send(method, params, sessionId);
    const read = async expression => {
      const res = await page('Runtime.evaluate', { expression, returnByValue: true });
      if (res.exceptionDetails) throw new Error('Keep page could not be read (' + res.result.className + ')');
      return res.result.value;
    };
    const notes = [];
    for (const [view, ready, empty] of [
      ['home', '/Take a note/i.test(document.body?.innerText || "")', /Notes you add appear here/i],
      ['archive', '[...document.querySelectorAll("h1,[role=heading]")].some(el => el.textContent.trim() === "Archive")',
        /Your archived notes appear here/i],
    ]) {
      const route = '#' + view;
      const goToList = () => page('Page.navigate', { url: keep + route });
      const board = async () => waitFor(() => read(`
        location.origin === 'https://keep.google.com' && location.hash === ${JSON.stringify(route)} &&
        (${ready}) ?
          (document.querySelectorAll(${JSON.stringify(boardCards)}).length ||
            (${empty}.test(document.body?.innerText || '') ? 0 : null)) : null
      `), view + ' notes');
      await goToList();
      const total = await board();
      for (let index = 0; index < total; index++) {
        const opened = await read(`(() => {
          if (location.hash !== ${JSON.stringify(route)}) return false;
          const cards = document.querySelectorAll(${JSON.stringify(boardCards)});
          if (cards.length !== ${total}) return false;
          const content = cards[${index}].querySelector('.IZ65Hb-s2gQvd');
          if (!content) return false;
          content.click();
          return true;
        })()`);
        if (!opened) throw new Error('Keep changed while its notes were being read');
        const note = await waitFor(() => read(`(() => {
          const match = location.hash.match(/^#NOTE\\/([A-Za-z0-9_-]+)$/);
          const card = document.querySelector(${JSON.stringify(editor)});
          if (!match || !card) return null;
          const title = card.querySelector('.IZ65Hb-YPqjbf[role=textbox]')?.innerText.trim() || '';
          const listContent = [...card.querySelectorAll('.IZ65Hb-Zmdv7e [role=checkbox]')].map(box => ({
            text: box.parentElement.querySelector('[role=textbox]')?.innerText.trim() || '',
            isChecked: box.getAttribute('aria-checked') === 'true',
          })).filter(item => item.text);
          return {
            id: match[1], title,
            textContent: card.querySelector('.IZ65Hb-vIzZGf-L9AdLc-haAclf')?.innerText.trim() || '',
            ...(listContent.length ? { listContent } : {}),
            isPinned: !!card.querySelector('[aria-label=Unpin]'),
            isArchived: ${view === 'archive'},
            sourceUrl: location.origin + location.pathname + location.hash,
          };
        })()`), 'Keep note editor');
        if (notes.some(previous => previous.id === note.id)) throw new Error('Keep note order changed during capture');
        notes.push(note);
        await goToList();
        await board();
      }
    }
    return notes;
  } finally {
    await chrome.send('Target.closeTarget', { targetId }).catch(() => {});
  }
}

let chrome;
try {
  chrome = await connectChrome();
  const notes = await capture(chrome);
  const data = process.env.CFV_DATA || join(root, 'data/private');
  const result = spawnSync('uv', [
    'run', '--locked', '--offline', 'python', '-m', 'defter', 'keep-sync',
    '--db', join(data, 'processed/cfv.sqlite'), '--life', join(data, 'life'),
  ], {
    cwd: root, env: { ...process.env, CFV_DATA: data },
    input: JSON.stringify(notes), stdio: ['pipe', 'inherit', 'inherit'],
  });
  if (result.error || result.status !== 0) throw new Error('Defter could not index the Keep snapshot');
} catch (error) {
  if (error.code === 'ENOENT') console.log('Waiting for the local Chrome profile or Defter index');
  else {
    console.error(error.message);
    process.exitCode = 1;
  }
} finally {
  chrome?.close();
}
