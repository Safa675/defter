import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const photosOrigin = 'https://photos.google.com';

async function connect(profile) {
  let endpoint;
  try {
    endpoint = readFileSync(join(profile, 'DevToolsActivePort'), 'utf8');
  } catch {
    throw new Error('Open the configured local Chrome session with remote debugging enabled.');
  }
  const [port, path] = endpoint.trim().split(/\r?\n/);
  if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535 ||
      !/^\/devtools\/browser\/[a-f\d-]+$/i.test(path)) {
    throw new Error('Chrome did not provide a local DevTools endpoint.');
  }
  const socket = new WebSocket('ws://127.0.0.1:' + port + path);
  try {
    await new Promise((resolve, reject) => {
      const fail = () => reject(new Error('Could not reach the configured local Chrome session.'));
      const timer = setTimeout(fail, 4000);
      socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
      socket.addEventListener('error', () => { clearTimeout(timer); fail(); }, { once: true });
    });
  } catch (error) {
    socket.close();
    throw error;
  }

  let nextId = 0;
  function send(method, params, sessionId) {
    return new Promise((resolve, reject) => {
      const id = ++nextId;
      const timer = setTimeout(() => finish(new Error('Chrome did not respond to ' + method + '.')), 4000);
      function finish(error, result) {
        clearTimeout(timer);
        socket.removeEventListener('message', receive);
        if (error) reject(error);
        else resolve(result);
      }
      function receive(event) {
        const response = JSON.parse(event.data);
        if (response.id === id) {
          finish(response.error ? new Error('Chrome could not complete ' + method + '.') : null, response.result);
        }
      }
      if (socket.readyState !== WebSocket.OPEN) {
        finish(new Error('Chrome closed the local connection.'));
        return;
      }
      socket.addEventListener('message', receive);
      socket.send(JSON.stringify({ id, method, params, sessionId }));
    });
  }
  return { send, close: () => socket.close() };
}

async function waitFor(read, message) {
  const until = performance.now() + 10000;
  while (performance.now() < until) {
    const value = await read();
    if (value != null) return value;
    await delay(125);
  }
  throw new Error(message);
}

async function search(page, read, query, limit) {
  await page('Page.navigate', { url: photosOrigin + '/' });
  await waitFor(() => read(() => {
    if (location.hostname === 'accounts.google.com') return 'signed-out';
    const input = [...document.querySelectorAll('input[role="combobox"]')].find(el => el.getClientRects().length);
    if (location.origin !== 'https://photos.google.com' || !input) return null;
    input.focus();
    input.select();
    return 'ready';
  }).then(state => {
    if (state === 'signed-out') throw new Error('Sign in to Google Photos in the configured Chrome session.');
    return state;
  }), 'Google Photos did not show a search box. Check the signed-in browser.');

  await page('Input.insertText', { text: query });
  const enter = { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 };
  await page('Input.dispatchKeyEvent', { ...enter, type: 'keyDown' });
  await page('Input.dispatchKeyEvent', { ...enter, type: 'keyUp' });

  return waitFor(() => read(max => {
    if (location.origin !== 'https://photos.google.com' || !/^(?:\/u\/\d+)?\/search\//.test(location.pathname)) return null;
    const results = new Map();
    for (const link of document.querySelectorAll('a[href*="/photo/"]')) {
      if (!link.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      const url = new URL(link.href);
      const match = url.pathname.match(/\/photo\/([A-Za-z0-9_-]+)$/);
      if (url.origin !== location.origin || !match) continue;
      const account = url.pathname.match(/^\/u\/\d+(?=\/)/)?.[0] || '';
      const canonical = url.origin + account + '/photo/' + match[1];
      if (!results.has(match[1])) {
        results.set(match[1], { url: canonical, label: link.getAttribute('aria-label') || 'Google Photos item' });
      }
      if (results.size >= max) break;
    }
    if (results.size) return [...results.values()];
    const emptyText = /no results(?: found)?|no (?:photos|matches) found|sonuç bulunamadı|fotoğraf bulunamadı/i;
    return emptyText.test(document.body?.innerText || '') ? [] : null;
  }, limit), 'Google Photos did not finish loading search results.');
}

async function openPhoto(page, read, url) {
  await page('Page.navigate', { url });
  const clip = await waitFor(() => read(item => {
    if (location.hostname === 'accounts.google.com') return 'signed-out';
    if (location.origin !== 'https://photos.google.com' || !location.pathname.endsWith('/photo/' + item)) return null;
    let best = null;
    for (const image of document.images) {
      if (!image.complete || !image.naturalWidth || !image.currentSrc ||
          !image.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      const host = new URL(image.currentSrc).hostname;
      if (!host.endsWith('.googleusercontent.com') && host !== 'photos.fife.usercontent.google.com') continue;
      const rect = image.getBoundingClientRect();
      const left = Math.max(0, rect.left);
      const top = Math.max(0, rect.top);
      const width = Math.min(innerWidth, rect.right) - left;
      const height = Math.min(innerHeight, rect.bottom) - top;
      if (width >= 60 && height >= 60 && (!best || width * height > best.width * best.height)) {
        best = { x: left + scrollX, y: top + scrollY, width, height, scale: 1 };
      }
    }
    return best;
  }, new URL(url).pathname.split('/').at(-1)).then(result => {
    if (result === 'signed-out') throw new Error('Sign in to Google Photos in the configured Chrome session.');
    return result;
  }), 'Could not open that photo. It may be unavailable, or it may be a video.');
  const image = await page('Page.captureScreenshot', { format: 'jpeg', quality: 88, clip });
  return image.data;
}

async function main() {
  const request = JSON.parse(readFileSync(0, 'utf8'));
  const chrome = await connect(process.argv[2]);
  let targetId;
  try {
    ({ targetId } = await chrome.send('Target.createTarget', { url: 'about:blank', background: true }));
    const { sessionId } = await chrome.send('Target.attachToTarget', { targetId, flatten: true });
    const page = (method, params) => chrome.send(method, params, sessionId);
    await page('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
    const read = async (fn, arg) => {
      const result = await page('Runtime.evaluate', {
        expression: '(' + fn.toString() + ')(' + JSON.stringify(arg) + ')', returnByValue: true,
      });
      if (result.exceptionDetails) return null;
      return result.result.value;
    };
    return request.action === 'search'
      ? await search(page, read, request.query, request.limit)
      : await openPhoto(page, read, request.url);
  } finally {
    if (targetId) await chrome.send('Target.closeTarget', { targetId }).catch(() => {});
    chrome.close();
  }
}

try {
  if (typeof WebSocket !== 'function') throw new Error('Google Photos access requires Node.js 22 or newer.');
  console.log(JSON.stringify(await main()));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
