import { setTimeout as delay } from 'node:timers/promises';

const photosOrigin = 'https://photos.google.com';

async function waitFor(read, message) {
  const until = performance.now() + 20000;
  while (performance.now() < until) {
    const value = await read();
    if (value != null) return value;
    await delay(125);
  }
  throw new Error(message);
}

async function search(page, read, query, limit) {
  await page('Page.navigate', { url: photosOrigin + '/search/' + encodeURIComponent(query) });
  const results = await waitFor(() => read(max => {
    if (location.hostname === 'accounts.google.com') return 'signed-out';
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
  if (results === 'signed-out') throw new Error('Sign in to Google Photos in the configured Chrome session.');
  return results;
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

export async function run(chrome, request) {
  let targetId;
  try {
    ({ targetId } = await chrome.send('Target.createTarget', { url: 'about:blank', background: false }));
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
  }
}
