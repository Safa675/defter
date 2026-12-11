const form = document.querySelector('form');
const status = document.querySelector('[role="status"]');
const itemPath = /^\/(?:u\/\d+\/)?photo\/[A-Za-z0-9_-]+$/;

async function start() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.url) return;
  const page = new URL(tab.url);
  if (page.origin !== 'https://photos.google.com' || !itemPath.test(page.pathname)) return;

  form.hidden = false;
  status.textContent = '';
  form.addEventListener('submit', event => {
    event.preventDefault();
    const fields = new FormData(form);
    const record = { url: page.origin + page.pathname, day: fields.get('day'), kind: fields.get('kind') };
    const download = document.createElement('a');
    const blobUrl = URL.createObjectURL(new Blob([JSON.stringify(record, null, 2)], { type: 'application/json' }));
    download.href = blobUrl;
    download.download = 'google-photos-' + Date.now() + '-' + page.pathname.split('/').pop() + '.json';
    document.body.append(download);
    download.click();
    download.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
    status.textContent = 'İndirilen kaydı Defter’ın life/photos klasörüne koyun.';
  });
}

start().catch(() => { status.textContent = 'Açık sekme okunamadı.'; });
