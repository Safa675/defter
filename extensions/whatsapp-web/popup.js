const $ = (id) => document.getElementById(id);

function fmtDate(val) {
  if (!val) return "—";
  const d = typeof val === "number" ? new Date(val * 1000) : new Date(val);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function setBanner(text, cls) {
  const el = $("banner");
  if (!text) {
    el.className = "msg";
    el.textContent = "";
    return;
  }
  el.className = `msg show ${cls}`;
  el.textContent = text;
}

function render(st) {
  const pill = $("pill");
  if (st.syncInFlight) {
    pill.className = "pill warn";
    pill.textContent = "Syncing…";
  } else if (!st.paired) {
    pill.className = st.needsLogin ? "pill warn" : "pill err";
    pill.textContent = st.needsLogin ? "Login needed" : "Offline";
  } else if (!st.waTabOpen) {
    pill.className = "pill warn";
    pill.textContent = "No WA tab";
  } else {
    pill.className = "pill ok";
    pill.textContent = "Ready";
  }

  $("storedCount").textContent = Number(st.totalStored || 0).toLocaleString();
  $("chatCount").textContent = Number(st.chats || 0).toLocaleString();
  $("waTabState").textContent = st.waTabOpen ? "Open" : "Not open";
  $("lastMsgTime").textContent = fmtDate(st.lastTs);
  $("lastSyncTime").textContent = fmtDate(st.lastSyncAt);

  $("baseUrl").value = st.baseUrl || "http://localhost:3050";
  $("openDefter").href = `${st.baseUrl || "http://localhost:3050"}/#connections`;
  $("autoSync").checked = st.autoSync !== false;
  $("intervalMin").value = st.intervalMin || 30;

  if (st.pairError) {
    setBanner(st.pairError, st.needsLogin ? "warn" : "err");
  } else if (st.lastError) {
    setBanner(st.lastError, "err");
  } else if (!st.waTabOpen) {
    setBanner("Keep a web.whatsapp.com tab open so Defter can read its local cache.", "warn");
  } else {
    setBanner("", "");
  }

  const busy = Boolean(st.syncInFlight);
  $("syncBtn").disabled = busy;
  $("fullBtn").disabled = busy;
}

async function refreshState() {
  const st = await chrome.runtime.sendMessage({ type: "GET_STATE" });
  if (st?.ok) render(st);
}

async function triggerSync(full) {
  $("syncBtn").disabled = true;
  $("fullBtn").disabled = true;
  $("pill").className = "pill warn";
  $("pill").textContent = "Syncing…";
  setBanner(full ? "Reading full local WhatsApp Web cache…" : "Reading new local messages…", "warn");
  try {
    const res = await chrome.runtime.sendMessage({ type: "SYNC_NOW", full });
    await refreshState();
    if (res?.ok) {
      setBanner(
        `Synced: +${res.added} new (${Number(res.totalStored || 0).toLocaleString()} total in ${res.chats} chats).`,
        "ok"
      );
    } else if (res?.error) {
      setBanner(res.error, res.needsLogin || res.waTabMissing ? "warn" : "err");
    }
  } finally {
    $("syncBtn").disabled = false;
    $("fullBtn").disabled = false;
  }
}

$("syncBtn").addEventListener("click", () => triggerSync(false));
$("fullBtn").addEventListener("click", () => triggerSync(true));

$("saveBtn").addEventListener("click", async () => {
  const payload = {
    type: "SAVE_SETTINGS",
    baseUrl: $("baseUrl").value,
    autoSync: $("autoSync").checked,
    intervalMin: Number($("intervalMin").value),
  };
  const manualTok = $("manualToken").value.trim();
  if (manualTok) payload.token = manualTok;
  const res = await chrome.runtime.sendMessage(payload);
  if (res?.ok) {
    $("manualToken").value = "";
    $("saveMsg").textContent = "Saved";
    render(res);
    setTimeout(() => {
      $("saveMsg").textContent = "";
    }, 1500);
  } else {
    setBanner(res?.error || "Could not save settings.", "err");
  }
});

refreshState();
