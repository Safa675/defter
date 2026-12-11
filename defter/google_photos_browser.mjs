import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { run } from './google_photos_page.mjs';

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
      const timer = setTimeout(fail, 30000);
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
      const timeout = method === 'Page.navigate' ? 15000 : 4000;
      const timer = setTimeout(() => finish(new Error('Chrome did not respond to ' + method + '.')), timeout);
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
  return { send, isOpen: () => socket.readyState === WebSocket.OPEN, close: () => socket.close() };
}

const requests = createInterface({ input: process.stdin, crlfDelay: Infinity });
let chrome;
try {
  for await (const line of requests) {
    try {
      if (typeof WebSocket !== 'function') throw new Error('Google Photos access requires Node.js 22 or newer.');
      chrome ??= await connect(process.argv[2]);
      const result = await run(chrome, JSON.parse(line));
      console.log(JSON.stringify({ result }));
    } catch (error) {
      console.log(JSON.stringify({ error: error.message }));
      if (!chrome || !chrome.isOpen()) break;
    }
  }
} finally {
  chrome?.close();
  requests.close();
}
