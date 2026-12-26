/* Read-only local sync from an open web.whatsapp.com tab into local Defter.
 * Zero WhatsApp network calls, zero DOM interaction, zero third-party hosts.
 */

const ALARM_NAME = "defter-wa-sync";
const DEFAULT_INTERVAL_MIN = 30;
const CHUNK_SIZE = 1000;
const OVERLAP_SEC = 120;
const DEFAULT_BASES = ["http://localhost:3050", "http://127.0.0.1:3050"];

let syncInFlight = false;

async function ensureAlarm() {
  const { autoSync = true, intervalMin = DEFAULT_INTERVAL_MIN } =
    await chrome.storage.local.get(["autoSync", "intervalMin"]);
  await chrome.alarms.clear(ALARM_NAME);
  if (autoSync) {
    chrome.alarms.create(ALARM_NAME, {
      delayInMinutes: 1,
      periodInMinutes: Math.max(5, Number(intervalMin) || DEFAULT_INTERVAL_MIN),
    });
  }
}

chrome.runtime.onInstalled.addListener(() => {
  ensureAlarm();
});

chrome.runtime.onStartup.addListener(() => {
  ensureAlarm();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME) {
    runSync({ full: false, trigger: "alarm" }).catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (msg.type === "SYNC_NOW") {
    runSync({ full: Boolean(msg.full), trigger: msg.full ? "manual-full" : "manual" })
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }
  if (msg.type === "GET_STATE") {
    getPopupState()
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }
  if (msg.type === "SAVE_SETTINGS") {
    saveSettings(msg)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }
  return false;
});

function normalizeBase(url) {
  const s = String(url || "").trim().replace(/\/+$/, "");
  if (!s) return "";
  if (!/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(s)) {
    throw new Error("Only local http://localhost or http://127.0.0.1 URLs are allowed.");
  }
  return s;
}

async function saveSettings(msg) {
  const update = {};
  if (msg.baseUrl !== undefined) {
    update.baseUrl = normalizeBase(msg.baseUrl) || DEFAULT_BASES[0];
  }
  if (msg.token !== undefined) {
    update.token = String(msg.token || "").trim();
  }
  if (msg.autoSync !== undefined) {
    update.autoSync = Boolean(msg.autoSync);
  }
  if (msg.intervalMin !== undefined) {
    update.intervalMin = Math.max(5, Math.min(1440, Number(msg.intervalMin) || DEFAULT_INTERVAL_MIN));
  }
  await chrome.storage.local.set(update);
  await ensureAlarm();
  return getPopupState();
}

async function findWhatsAppTab() {
  const tabs = await chrome.tabs.query({ url: "https://web.whatsapp.com/*" });
  if (!tabs.length) return null;
  return tabs.find((t) => t.active) || tabs[0];
}

async function fetchJson(url, opts) {
  const resp = await fetch(url, opts);
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  return { status: resp.status, ok: resp.ok, data };
}

async function ensurePaired() {
  const stored = await chrome.storage.local.get(["baseUrl", "token"]);
  const candidates = [];
  if (stored.baseUrl) candidates.push(stored.baseUrl);
  for (const b of DEFAULT_BASES) {
    if (!candidates.includes(b)) candidates.push(b);
  }

  // 1. Reuse existing bearer token if valid
  if (stored.token) {
    for (const base of candidates) {
      try {
        const res = await fetchJson(`${base}/api/whatsapp-web/status`, {
          method: "GET",
          headers: { Authorization: `Bearer ${stored.token}` },
        });
        if (res.ok && res.data?.ok) {
          if (stored.baseUrl !== base) {
            await chrome.storage.local.set({ baseUrl: base });
          }
          return { ok: true, baseUrl: base, token: stored.token, serverStatus: res.data };
        }
      } catch {
        // try next candidate
      }
    }
  }

  // 2. Auto-pair using an active logged-in Defter browser session cookie
  let sawReachable = false;
  let sawUnauthed = false;
  for (const base of candidates) {
    try {
      const res = await fetchJson(`${base}/api/whatsapp-web/pair`, {
        method: "GET",
        credentials: "include",
      });
      sawReachable = true;
      if (res.ok && res.data?.ok && res.data?.token) {
        await chrome.storage.local.set({ baseUrl: base, token: res.data.token });
        return { ok: true, baseUrl: base, token: res.data.token, serverStatus: res.data };
      }
      if (res.status === 401) {
        sawUnauthed = true;
      }
    } catch {
      // server not listening on this host
    }
  }

  if (sawUnauthed) {
    return {
      ok: false,
      needsLogin: true,
      error: "Log in to Defter at http://localhost:3050 once, then click Sync now.",
    };
  }
  if (!sawReachable) {
    return {
      ok: false,
      serverDown: true,
      error: "Local Defter server is not reachable on localhost:3050.",
    };
  }
  return { ok: false, error: "Could not pair with Defter server." };
}

async function getPopupState() {
  const st = await chrome.storage.local.get([
    "baseUrl",
    "token",
    "autoSync",
    "intervalMin",
    "lastSyncAt",
    "lastCheckedAt",
    "lastAdded",
    "totalStored",
    "chats",
    "dbMessages",
    "lastTs",
    "lastError",
    "lastTrigger",
  ]);
  const waTab = await findWhatsAppTab();
  const pair = await ensurePaired();
  const serverStatus = pair.ok ? pair.serverStatus : null;
  return {
    ok: true,
    syncInFlight,
    paired: pair.ok,
    needsLogin: Boolean(pair.needsLogin),
    serverDown: Boolean(pair.serverDown),
    pairError: pair.ok ? null : pair.error,
    waTabOpen: Boolean(waTab),
    baseUrl: pair.baseUrl || st.baseUrl || DEFAULT_BASES[0],
    hasToken: Boolean(pair.token || st.token),
    autoSync: st.autoSync !== false,
    intervalMin: st.intervalMin || DEFAULT_INTERVAL_MIN,
    lastSyncAt: serverStatus?.syncedAt || st.lastSyncAt || null,
    lastCheckedAt: st.lastCheckedAt || null,
    lastAdded: st.lastAdded ?? null,
    totalStored: serverStatus?.storedMessages ?? st.totalStored ?? 0,
    chats: serverStatus?.chats ?? st.chats ?? 0,
    dbMessages: serverStatus?.dbMessages ?? st.dbMessages ?? null,
    lastTs: serverStatus?.lastTs ?? st.lastTs ?? null,
    lastError: st.lastError || null,
    lastTrigger: st.lastTrigger || null,
  };
}

/* Executed strictly read-only inside the open web.whatsapp.com tab (MAIN world).
 * Reads only local IndexedDB (`model-storage`) + in-memory `WAWebDbEncryptionKey`.
 * Performs zero network calls and zero DOM writes.
 */
async function extractMessagesInMainWorld(sinceTs) {
  const SKIP_TYPES = new Set([
    "gp2",
    "notification_template",
    "e2e_notification",
    "message_history_notice",
    "group-history",
    "ciphertext",
    "pinned_message",
    "biz_content_placeholder",
    "message_edit_encrypted",
    "call_log",
    "protocol",
    "broadcast",
  ]);
  const MEDIA_TYPES = new Set([
    "image",
    "video",
    "document",
    "ptt",
    "audio",
    "sticker",
    "location",
    "vcard",
    "poll_creation",
    "album",
  ]);

  if (typeof window.require !== "function") {
    return { ok: false, error: "WhatsApp Web is still loading (require unavailable)." };
  }

  let msgKeys = [];
  let encKeys = [];
  try {
    const mod = window.require("WAWebDbEncryptionKey");
    const store = mod && mod.DbEncKeyStore;
    if (!store) {
      return { ok: false, error: "WhatsApp Web DbEncKeyStore unavailable (not logged in yet?)." };
    }
    try {
      msgKeys = store.getDbMsgEncKeys({ tableName: "message" }) || [];
    } catch {
      msgKeys = [];
    }
    try {
      encKeys = store.getEncKeys() || [];
    } catch {
      encKeys = [];
    }
  } catch (err) {
    return { ok: false, error: "Could not access WAWebDbEncryptionKey: " + String(err?.message || err) };
  }

  if (!msgKeys.length && !encKeys.length) {
    return { ok: false, error: "WhatsApp Web encryption keys are not loaded yet. Wait a few seconds and retry." };
  }

  const openDb = (name) =>
    new Promise((resolve, reject) => {
      const req = indexedDB.open(name);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB open failed"));
    });

  const readAllMap = (db, storeName, keyField) =>
    new Promise((resolve) => {
      const map = new Map();
      if (!db.objectStoreNames.contains(storeName)) return resolve(map);
      const tx = db.transaction(storeName, "readonly");
      const req = tx.objectStore(storeName).openCursor();
      req.onsuccess = (e) => {
        const c = e.target.result;
        if (!c) return resolve(map);
        const v = c.value;
        const k = keyField ? v?.[keyField] : c.key;
        if (k != null) map.set(String(k), v);
        c.continue();
      };
      req.onerror = () => resolve(map);
    });

  function parsePb(buf) {
    const fields = {};
    let i = 0;
    const readVarint = () => {
      let val = 0;
      let shift = 0;
      while (i < buf.length) {
        const b = buf[i++];
        if (shift < 28) val |= (b & 0x7f) << shift;
        if ((b & 0x80) === 0) break;
        shift += 7;
      }
      return val >>> 0;
    };
    while (i < buf.length) {
      const tag = readVarint();
      const fn = tag >>> 3;
      const wt = tag & 7;
      if (fn === 0) break;
      if (wt === 2) {
        const len = readVarint();
        if (i + len > buf.length) break;
        const slice = buf.slice(i, i + len);
        i += len;
        (fields[fn] ||= []).push(slice);
      } else if (wt === 0) {
        (fields[fn] ||= []).push(readVarint());
      } else if (wt === 1) {
        i += 8;
      } else if (wt === 5) {
        i += 4;
      } else {
        break;
      }
    }
    return fields;
  }

  const decoder = new TextDecoder("utf-8");

  async function decryptOpaque(opaque) {
    if (!opaque || !opaque.iv || !opaque._data) return null;
    for (const arr of [msgKeys, encKeys]) {
      if (!arr || !arr.length) continue;
      const entry = arr.find((k) => k.id === opaque._keyId) || arr[0];
      if (!entry?.key) continue;
      try {
        const pt = await crypto.subtle.decrypt(
          { name: "AES-CBC", iv: opaque.iv },
          entry.key,
          opaque._data
        );
        const outer = parsePb(new Uint8Array(pt));
        const innerBuf = outer[1]?.[0];
        if (!innerBuf) return null;
        const inner = parsePb(innerBuf);
        const candidate =
          inner[1]?.[0] || // body
          inner[2]?.[0] || // caption
          inner[12]?.[0] || // title
          inner[4]?.[0] || // loc
          null;
        return candidate ? decoder.decode(candidate) : "";
      } catch {
        // try fallback key list
      }
    }
    return null;
  }

  const ms = await openDb("model-storage");
  try {
    const [chats, contacts, groups] = await Promise.all([
      readAllMap(ms, "chat", "id"),
      readAllMap(ms, "contact", "id"),
      readAllMap(ms, "group-metadata", "id"),
    ]);

    const rawCandidates = [];
    let totalScanned = 0;
    await new Promise((resolve, reject) => {
      const tx = ms.transaction("message", "readonly");
      const req = tx.objectStore("message").openCursor();
      req.onsuccess = (e) => {
        const c = e.target.result;
        if (!c) return resolve();
        totalScanned++;
        const v = c.value;
        if (v && typeof v.id === "string" && typeof v.t === "number" && v.t >= sinceTs) {
          const msgType = String(v.type || "chat").toLowerCase();
          if (!SKIP_TYPES.has(msgType)) {
            const parts = v.id.split("_");
            const chatJid = parts[1] || "";
            if (chatJid && !chatJid.endsWith("@broadcast") && !chatJid.endsWith("@newsletter")) {
              rawCandidates.push({ v, msgType, chatJid });
            }
          }
        }
        c.continue();
      };
      req.onerror = () => reject(req.error || new Error("Message cursor failed"));
    });

    // WhatsApp keeps base64 placeholders ("+AbC9…=") where a contact has no name yet: never a human's name.
    const JUNK_NAME = /^\+[A-Za-z0-9+/]*={1,2}$/;
    const firstName = (...names) => names.find((n) => n && !JUNK_NAME.test(String(n).trim())) || null;

    // An account's phone number is missing from most `@lid` contacts. Other local records can still name it: a lid
    // mapping store, the contact's own fields, or the phone contact that points back at the lid.
    const jidText = (v) => (typeof v === "string" ? v : v && typeof v === "object" ? v._serialized || "" : "");
    const isLid = (s) => /^\d+@lid$/.test(s);
    const phoneOf = (s) => (/^\d{8,15}@(c\.us|s\.whatsapp\.net)$/.test(s) ? s.split("@")[0] : null);
    const lidPhones = new Map();
    const learn = (key, row, bareFields) => {
      const values = [jidText(key), ...Object.values(row && typeof row === "object" ? row : {}).map(jidText), jidText(row)];
      const lids = [...new Set(values.filter(isLid))];
      let phones = [...new Set(values.map(phoneOf).filter(Boolean))];
      if (!phones.length && bareFields) {
        phones = [...new Set(bareFields.map((f) => String(row?.[f] ?? "").replace(/^\+/, "")).filter((v) => /^\d{8,15}$/.test(v)))];
      }
      if (lids.length === 1 && phones.length === 1) lidPhones.set(lids[0], phones[0]);
    };
    for (const name of ms.objectStoreNames) {
      if (!/lid/i.test(name) || !/map|pn|phone/i.test(name)) continue;
      for (const [key, row] of await readAllMap(ms, name, null)) learn(key, row, ["phoneNumber", "phone", "pn"]);
    }
    for (const [key, c] of contacts) {
      if (!c?.phoneNumber) learn(key, { id: c?.id, lid: c?.lid, pn: c?.pn, phone: c?.phone }, ["pn", "phone"]);
    }

    const resolveContactName = (jid) => {
      if (!jid) return null;
      const c = contacts.get(jid);
      if (!c) return null;
      return firstName(c.name, c.pushname, c.shortName);
    };

    const resolveContactPhone = (jid) => {
      if (!jid) return null;
      const c = contacts.get(jid);
      if (c && c.phoneNumber) return jidText(c.phoneNumber) || String(c.phoneNumber);
      if (jid.endsWith("@c.us")) return jid.split("@")[0];
      return lidPhones.get(jid) || null;
    };

    const messages = [];
    let maxTs = 0;
    let decryptFailures = 0;

    for (const item of rawCandidates) {
      const { v, msgType, chatJid } = item;
      const isGroup = chatJid.endsWith("@g.us");
      const fromMe = v.id.startsWith("true_");

      let text = "";
      if (v.msgRowOpaqueData) {
        const dec = await decryptOpaque(v.msgRowOpaqueData);
        if (dec === null) {
          decryptFailures++;
          if (!MEDIA_TYPES.has(msgType) && msgType !== "revoked") continue;
        } else {
          text = dec.trim();
        }
      } else if (typeof v.body === "string") {
        text = v.body.trim();
      } else if (typeof v.caption === "string") {
        text = v.caption.trim();
      }

      if (!text && !MEDIA_TYPES.has(msgType) && msgType !== "revoked") {
        continue;
      }

      const chatRec = chats.get(chatJid);
      const grpRec = isGroup ? groups.get(chatJid) : null;
      const chatPhone = isGroup ? null : resolveContactPhone(chatJid);
      const chatName =
        firstName(chatRec?.name, grpRec?.subject) ||
        resolveContactName(chatJid) ||
        chatPhone ||
        chatJid;

      const authorJid =
        typeof v.author === "string"
          ? v.author
          : v.author && typeof v.author === "object" && v.author._serialized
            ? String(v.author._serialized)
            : null;
      const senderJid = isGroup ? authorJid : (fromMe ? null : chatJid);
      const senderPhone = fromMe ? null : resolveContactPhone(senderJid);
      const senderName = fromMe
        ? null
        : resolveContactName(senderJid) || (isGroup ? senderPhone || senderJid : chatName);

      if (v.t > maxTs) maxTs = v.t;
      messages.push({
        id: v.id,
        t: v.t,
        chat_jid: chatJid,
        chat: String(chatName),
        chat_type: isGroup ? "group" : "dm",
        from_me: fromMe,
        sender: senderName ? String(senderName) : null,
        sender_jid: senderJid,
        phone: senderPhone,
        type: msgType,
        text,
      });
    }

    messages.sort((a, b) => a.t - b.t || (a.id < b.id ? -1 : 1));
    return {
      ok: true,
      totalScanned,
      extractedCount: messages.length,
      decryptFailures,
      maxTs: maxTs || null,
      messages,
    };
  } finally {
    ms.close();
  }
}

async function setBadge(text, color) {
  try {
    await chrome.action.setBadgeText({ text });
    if (color) await chrome.action.setBadgeBackgroundColor({ color });
  } catch {
    // ignore
  }
}

async function runSync({ full = false, trigger = "manual" } = {}) {
  if (syncInFlight) {
    return { ok: false, error: "Sync already in progress." };
  }
  syncInFlight = true;
  const nowIso = new Date().toISOString();
  try {
    const pair = await ensurePaired();
    if (!pair.ok) {
      await chrome.storage.local.set({ lastCheckedAt: nowIso, lastError: pair.error, lastTrigger: trigger });
      await setBadge("!", "#b85d19");
      return { ok: false, error: pair.error, needsLogin: pair.needsLogin, serverDown: pair.serverDown };
    }

    const waTab = await findWhatsAppTab();
    if (!waTab || !waTab.id) {
      const msg = "No open web.whatsapp.com tab found.";
      // Silent skip on background alarm so we don't show a noisy error badge when WhatsApp isn't open
      if (trigger === "alarm") {
        await chrome.storage.local.set({ lastCheckedAt: nowIso, lastTrigger: trigger });
      } else {
        await chrome.storage.local.set({ lastCheckedAt: nowIso, lastError: msg, lastTrigger: trigger });
      }
      return { ok: false, error: msg, waTabMissing: true };
    }

    const stored = await chrome.storage.local.get(["lastTs"]);
    const baseLastTs = Number(pair.serverStatus?.lastTs || stored.lastTs || 0);
    const sinceTs = full ? 0 : Math.max(0, baseLastTs - OVERLAP_SEC);

    const execResults = await chrome.scripting.executeScript({
      target: { tabId: waTab.id },
      world: "MAIN",
      func: extractMessagesInMainWorld,
      args: [sinceTs],
    });
    const extracted = execResults?.[0]?.result;
    if (!extracted || !extracted.ok) {
      const errMsg = extracted?.error || "Failed to read local WhatsApp Web cache.";
      await chrome.storage.local.set({ lastCheckedAt: nowIso, lastError: errMsg, lastTrigger: trigger });
      await setBadge("!", "#a53846");
      return { ok: false, error: errMsg };
    }

    const msgs = extracted.messages || [];
    if (!msgs.length && !full) {
      await chrome.storage.local.set({
        lastCheckedAt: nowIso,
        lastAdded: 0,
        lastError: null,
        lastTrigger: trigger,
      });
      await setBadge("", "#254d46");
      return {
        ok: true,
        added: 0,
        extracted: 0,
        totalStored: pair.serverStatus?.storedMessages ?? 0,
        chats: pair.serverStatus?.chats ?? 0,
      };
    }

    let totalAdded = 0;
    let lastResp = null;
    const totalChunks = Math.max(1, Math.ceil(msgs.length / CHUNK_SIZE));
    for (let i = 0; i < totalChunks; i++) {
      const chunk = msgs.slice(i * CHUNK_SIZE, (i + 1) * CHUNK_SIZE);
      const finalize = i === totalChunks - 1;
      const res = await fetchJson(`${pair.baseUrl}/api/whatsapp-web/sync`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${pair.token}`,
        },
        body: JSON.stringify({ messages: chunk, finalize }),
      });
      if (!res.ok || !res.data?.ok) {
        const errMsg = `Defter sync failed (HTTP ${res.status}): ${res.data?.error || "error"}`;
        if (res.status === 401) {
          await chrome.storage.local.remove("token");
        }
        await chrome.storage.local.set({ lastCheckedAt: nowIso, lastError: errMsg, lastTrigger: trigger });
        await setBadge("!", "#a53846");
        return { ok: false, error: errMsg };
      }
      totalAdded += Number(res.data.added || 0);
      lastResp = res.data;
    }

    await chrome.storage.local.set({
      lastSyncAt: lastResp?.syncedAt || nowIso,
      lastCheckedAt: nowIso,
      lastAdded: totalAdded,
      totalStored: lastResp?.totalStored ?? msgs.length,
      chats: lastResp?.chats ?? 0,
      dbMessages: lastResp?.indexed?.messages ?? null,
      lastTs: lastResp?.lastTs ?? extracted.maxTs ?? baseLastTs,
      lastError: null,
      lastTrigger: trigger,
    });
    await setBadge("", "#254d46");
    return {
      ok: true,
      added: totalAdded,
      extracted: msgs.length,
      decryptFailures: extracted.decryptFailures || 0,
      totalStored: lastResp?.totalStored ?? msgs.length,
      chats: lastResp?.chats ?? 0,
      indexed: lastResp?.indexed || null,
    };
  } catch (err) {
    const errMsg = String(err?.message || err);
    await chrome.storage.local.set({ lastCheckedAt: nowIso, lastError: errMsg, lastTrigger: trigger });
    await setBadge("!", "#a53846");
    return { ok: false, error: errMsg };
  } finally {
    syncInFlight = false;
  }
}
