"""Local WhatsApp Web snapshot store (fed by extensions/whatsapp-web on 127.0.0.1)."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import tempfile
from contextlib import closing
from pathlib import Path

from defter.timeline.sources.contacts import e164

WEB_SYNC_FILENAME = "web-sync.jsonl"
STATE_FILENAME = "web-sync-state.json"

SKIP_TYPES = frozenset({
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
    "system",
    "unknown",
})

MEDIA_LABELS = {
    "image": "[fotoğraf]",
    "video": "[video]",
    "document": "[belge]",
    "ptt": "[sesli mesaj]",
    "audio": "[ses]",
    "sticker": "[çıkartma]",
    "location": "[konum]",
    "vcard": "[kişi kartı]",
    "poll_creation": "[anket]",
    "album": "[albüm]",
}

MEDIA_TYPES = frozenset(MEDIA_LABELS)


# WhatsApp keeps base64 placeholders such as "+AbC9…=" where a contact has no name yet. Never a human's name.
JUNK_NAME = re.compile(r"^\+[A-Za-z0-9+/]*={1,2}$")
_JID = re.compile(r"^[0-9A-Za-z.:_-]+@(?:lid|c\.us|s\.whatsapp\.net|g\.us)$")


def _clean_str(val) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def clean_name(val) -> str | None:
    """A display name, or None for an empty one or a base64 placeholder."""
    s = _clean_str(val)
    return None if s is None or JUNK_NAME.match(s) else s


def is_jid(name: str | None) -> bool:
    """True when the "name" is only a WhatsApp identifier."""
    return bool(name and _JID.match(name))


def normalize_web_message(raw: dict) -> dict | None:
    """Validate and normalize one message exported from WhatsApp Web IndexedDB."""
    if not isinstance(raw, dict):
        return None
    msg_id = _clean_str(raw.get("id"))
    chat_jid = _clean_str(raw.get("chat_jid"))
    if not msg_id or not chat_jid:
        return None
    if chat_jid.endswith(("@broadcast", "@newsletter")):
        return None
    msg_type = (_clean_str(raw.get("raw_type")) or _clean_str(raw.get("type")) or "chat").lower()
    if msg_type in SKIP_TYPES:
        return None

    try:
        ts = int(raw["t"])
    except (KeyError, TypeError, ValueError):
        return None
    if ts <= 0:
        return None

    from_me = bool(raw.get("from_me"))
    chat_type = "group" if (raw.get("chat_type") == "group" or chat_jid.endswith("@g.us")) else "dm"
    chat = clean_name(raw.get("chat")) or chat_jid
    sender = clean_name(raw.get("sender"))
    sender_jid = _clean_str(raw.get("sender_jid"))
    raw_phone = _clean_str(raw.get("phone"))
    phone = e164(raw_phone.split("@")[0]) if raw_phone else None

    text = raw.get("text")
    text = str(text).strip() if text is not None else ""
    if msg_type in ("revoked", "deleted"):
        body_type = "deleted"
        body = "[silinmiş mesaj]"
    elif msg_type in MEDIA_TYPES or msg_type == "media":
        body_type = "media"
        body = text if text else MEDIA_LABELS.get(msg_type, "[medya]")
    else:
        if not text:
            return None
        body_type = "text"
        body = text

    return {
        "id": msg_id,
        "t": ts,
        "chat_jid": chat_jid,
        "chat": chat,
        "chat_type": chat_type,
        "from_me": from_me,
        "sender": sender,
        "sender_jid": sender_jid,
        "phone": phone,
        "raw_type": msg_type,
        "type": body_type,
        "text": body,
    }


def _keep_known(rec: dict, prev: dict) -> dict:
    """A later sync that no longer knows the sender's phone or name does not erase what an earlier one knew."""
    if prev.get("sender_jid") == rec["sender_jid"]:
        rec["phone"] = rec["phone"] or prev.get("phone")
        if not rec["from_me"] and (rec["sender"] is None or is_jid(rec["sender"])):
            rec["sender"] = prev.get("sender") or rec["sender"]
    if is_jid(rec["chat"]):
        rec["chat"] = prev.get("chat") or rec["chat"]
    return rec


def _atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_web_messages(folder: Path) -> list[dict]:
    """Read deduplicated normalized messages from web-sync.jsonl, ordered by (t, id)."""
    path = folder / WEB_SYNC_FILENAME
    if not path.is_file():
        return []
    by_id: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        norm_rec = normalize_web_message(rec)
        if norm_rec is not None:
            by_id[norm_rec["id"]] = norm_rec
    return sorted(by_id.values(), key=lambda m: (m["t"], m["id"]))


def web_sync_status(folder: Path) -> dict:
    """Return lightweight status of the local WhatsApp Web sync store."""
    state_path = folder / STATE_FILENAME
    if state_path.is_file():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(st, dict) and "totalStored" in st:
                return {
                    "storedMessages": int(st.get("totalStored") or 0),
                    "chats": int(st.get("chats") or 0),
                    "lastTs": st.get("lastTs"),
                    "syncedAt": st.get("syncedAt"),
                }
        except (OSError, ValueError, TypeError):
            pass
    msgs = load_web_messages(folder)
    if not msgs:
        return {"storedMessages": 0, "chats": 0, "lastTs": None, "syncedAt": None}
    return {
        "storedMessages": len(msgs),
        "chats": len({m["chat_jid"] for m in msgs}),
        "lastTs": max(m["t"] for m in msgs),
        "syncedAt": dt.datetime.fromtimestamp(
            (folder / WEB_SYNC_FILENAME).stat().st_mtime, tz=dt.timezone.utc
        ).isoformat(),
    }


def merge_web_messages(folder: Path, incoming: list[dict]) -> dict:
    """Merge incoming messages into web-sync.jsonl atomically, keyed by WhatsApp message id."""
    existing = {m["id"]: m for m in load_web_messages(folder)}
    received = 0
    added = 0
    updated = 0
    skipped = 0
    for raw in incoming:
        received += 1
        rec = normalize_web_message(raw)
        if rec is None:
            skipped += 1
            continue
        prev = existing.get(rec["id"])
        if prev is None:
            existing[rec["id"]] = rec
            added += 1
        elif prev != _keep_known(rec, prev):
            existing[rec["id"]] = rec
            updated += 1

    ordered = sorted(existing.values(), key=lambda m: (m["t"], m["id"]))
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    last_ts = ordered[-1]["t"] if ordered else None
    chats = len({m["chat_jid"] for m in ordered})

    if added or updated or not (folder / WEB_SYNC_FILENAME).is_file():
        lines = "\n".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) for m in ordered)
        _atomic_write_text(folder / WEB_SYNC_FILENAME, (lines + "\n") if lines else "")

    state = {
        "totalStored": len(ordered),
        "chats": chats,
        "lastTs": last_ts,
        "syncedAt": now_iso,
    }
    _atomic_write_text(folder / STATE_FILENAME, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return {
        "received": received,
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "totalStored": len(ordered),
        "chats": chats,
        "lastTs": last_ts,
        "syncedAt": now_iso,
    }


def save_web_sync(
    index: Path,
    life_dir: Path,
    incoming: list[dict],
    *,
    finalize: bool = True,
) -> dict:
    """Persist a WhatsApp Web sync batch and optionally re-index WhatsApp under the Defter DB lock."""
    from .life import ingest_whatsapp, read_me
    from .store import connect_live_rw

    index = index.resolve(strict=True)
    life_dir = life_dir.resolve()
    wa_dir = life_dir / "whatsapp"
    with open(index.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(connect_live_rw(index)) as conn, conn:
            mode = conn.execute("SELECT value FROM meta WHERE key='brain_mode'").fetchone()
            if mode is None or mode[0] != "private":
                raise ValueError("WhatsApp Web sync needs the private local index")
            merge_stats = merge_web_messages(wa_dir, incoming)
            indexed = None
            if finalize:
                indexed = ingest_whatsapp(conn, wa_dir, read_me(life_dir))
            return {**merge_stats, "finalized": bool(finalize), "indexed": indexed}
