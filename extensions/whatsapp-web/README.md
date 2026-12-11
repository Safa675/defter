# Defter WhatsApp Web Sync (Chrome Extension)

Read-only local bridge from your open `https://web.whatsapp.com/` tab into your local Defter server (`http://localhost:3050`).

- **Zero WhatsApp network traffic:** reads only your browser's local `model-storage` IndexedDB cache using WhatsApp Web's own in-memory `WAWebDbEncryptionKey` store.
- **Zero phone dependency:** works as long as your laptop's normal `web.whatsapp.com` tab is open.
- **Loopback-only & authenticated:** auto-pairs once with your logged-in local Defter session (`GET /api/whatsapp-web/pair`), stores a per-machine bearer token in Chrome local storage, and posts incremental batches to `POST /api/whatsapp-web/sync`.
- **Automatic deduplication:** merges cleanly with existing manual `.txt`/`.zip` exports in `data/private/life/whatsapp/`.

## Install (10 seconds)

1. Open `chrome://extensions` in Chrome.
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select this directory (`extensions/whatsapp-web`).
4. Make sure you are signed in to `http://localhost:3050` and have `https://web.whatsapp.com/` open.
5. Click the extension icon → **Sync now** (after the initial backfill, it syncs automatically every 30 minutes).
