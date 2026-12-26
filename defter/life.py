"""Personal sources for the CFV site, from files an Android user can export: WhatsApp chats, Google Takeout.

Layout of the life folder (default data/private/life, outside git):
    calendar/*.ics      Takeout > Calendar
    mail/*.mbox         Takeout > Mail. Only headers and a 200-character snippet are kept, never whole bodies.
    gmail/<address>/    written by `defter mail-sync` (defter.mail, IMAP), same limits. Use this or mbox, not both.
    contacts/*.vcf      Takeout > Contacts, or any vCard export
    keep/*.json         Google Keep snapshots
    strava/             Strava bulk export zip or its activities.csv (defter.strava)
    youtube-music/      Takeout watch history, JSON or HTML (defter.youtube_music)
    linkedin/           LinkedIn data export: messages.csv, Connections.csv (defter.linkedin)
    instagram/          Meta "Download your information" JSON export (defter.instagram)
    whatsapp/*.txt|zip  WhatsApp "Export chat" files (without media)
    whatsapp/web-sync.jsonl  optional, written by extensions/whatsapp-web on 127.0.0.1
    me.txt              optional, one per line: your WhatsApp display names and e-mail addresses
`refresh --life` reads the folder on the machine that runs it. The VPS refresh never gets this folder, and the
change log hides these kinds from `delta`, so agents served from the VPS see none of it.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import mailbox
import quopri
import re
import shutil
import unicodedata
import zipfile
from collections import Counter
from email import message_from_bytes, policy
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.sources import calendar_ics, gmail
from defter.timeline.sources.contacts import e164, whatsapp_jid
from defter.timeline.timeutil import DEFAULT_TZ

from . import github as github_source
from . import instagram, linkedin, strava, youtube_music
from .export_files import import_safely
from .keep import ingest_keep, save_takeout
from .whatsapp_web import clean_name, is_jid, load_web_messages

IMPORTER = "defter.life@1"
SNIPPET = 200
SKIP_LABELS = {"spam", "trash", "drafts", "draft"}
_PROTON_LABELS = {"0": "INBOX", "1": "DRAFT", "2": "SENT", "3": "TRASH", "4": "SPAM",
                  "6": "ARCHIVE", "7": "SENT", "8": "DRAFT", "10": "STARRED"}
_MSG_ID = re.compile(r"<([^>\s]+)>")

# ------------------------------------------------------------------ WhatsApp
_ANDROID = re.compile(r"^(\d{1,2})[./](\d{1,2})[./](\d{2,4}),?\s(\d{1,2}):(\d{2})(?::(\d{2}))?\s?([AaPp][Mm])?\s-\s(.*)$")
_IOS = re.compile(r"^\[(\d{1,2})[./](\d{1,2})[./](\d{2,4}),?\s(\d{1,2}):(\d{2})(?::(\d{2}))?\s?([AaPp][Mm])?\]\s(.*)$")
_CHAT_NAME = re.compile(r"^WhatsApp (?:Chat with|Chat -|Sohbeti -|Sohbeti:?)\s*(.+)$", re.I)
_INVISIBLE = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮﻿"), None)
_MEDIA = ("<media omitted>", "<medya dahil edilmedi>", "(file attached)", "(dosya ekli)", "image omitted",
          "video omitted", "audio omitted", "sticker omitted", "gif omitted", "document omitted")
_DELETED = ("this message was deleted", "you deleted this message", "bu mesaj silindi", "bu mesajı sildiniz")


def norm(text: str) -> str:
    """Comparison form of a name: Turkish-folded, no accents, lower case, single spaces."""
    text = text.replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def parse_whatsapp(text: str) -> list[dict]:
    """Messages of one exported chat as {t, sender, text}; system lines have sender None, continuations are joined.

    The day/month order is read from the file: a first number above 12 means day first, a second one above 12 month
    first, and a file with neither is taken as day first (Turkey).
    """
    text = text.translate(_INVISIBLE).replace(" ", " ").replace(" ", " ")
    rows, tail = [], None
    for line in text.splitlines():
        m = _ANDROID.match(line) or _IOS.match(line)
        if m:
            rows.append([m.groups(), []])
            rows[-1][1].append(m.group(8))
        elif rows:
            rows[-1][1].append(line)
    firsts = [int(g[0]) for g, _ in rows]
    seconds = [int(g[1]) for g, _ in rows]
    day_first = any(n > 12 for n in firsts) or not any(n > 12 for n in seconds)
    out = []
    for g, lines in rows:
        a, b, year, hour, minute, second, ampm, _ = g
        day, month = (int(a), int(b)) if day_first else (int(b), int(a))
        year = int(year) + (2000 if int(year) < 100 else 0)
        hour = int(hour)
        if ampm:
            hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
        try:
            t = dt.datetime(year, month, day, hour, int(minute), int(second or 0), tzinfo=DEFAULT_TZ)
        except ValueError:
            if out:  # not a real timestamp: part of the previous message
                out[-1]["text"] += "\n" + "\n".join(lines)
            continue
        body = "\n".join(lines)
        who = re.match(r"^([^:\n]{1,60}?): (.*)$", body, re.S)
        out.append({"t": t, "sender": who.group(1).strip() if who else None, "text": (who.group(2) if who else body).strip()})
    return out


def chat_name(path_name: str) -> str:
    stem = path_name[:-4] if path_name.lower().endswith((".txt", ".zip")) else path_name
    m = _CHAT_NAME.match(stem)
    return (m.group(1) if m else stem).strip()


def whatsapp_chats(folder: Path) -> dict[str, list[dict]]:
    """Every export in the folder, by chat name; two exports of one chat (a zip and a text file) are merged."""
    merged: dict[str, dict[tuple, list[dict]]] = {}
    for path in sorted(folder.glob("*")):
        texts = []
        if path.suffix.lower() == ".txt":
            texts.append((path.name, path.read_text(encoding="utf-8-sig", errors="replace")))
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if info.filename.lower().endswith(".txt") and "__MACOSX" not in info.filename:
                        texts.append((path.name, z.read(info).decode("utf-8-sig", errors="replace")))
        for name, body in texts:
            per_file: dict[tuple, list[dict]] = {}
            for m in parse_whatsapp(body):
                per_file.setdefault((m["t"], m["sender"], m["text"]), []).append(m)
            chat = merged.setdefault(chat_name(name), {})
            for key, rows in per_file.items():  # a message in two exports is one; the same line twice in one export is two
                if len(rows) > len(chat.get(key, [])):
                    chat[key] = rows
    return {chat: [m for rows in keyed.values() for m in rows] for chat, keyed in merged.items()}


def _wa_dedupe_text(text: str, msg_type: str) -> str:
    if msg_type == "media":
        return "[medya]"
    if msg_type == "deleted":
        return "[silinmiş mesaj]"
    return " ".join(text.translate(_INVISIBLE).split())


def _phone_jid(phone: str | None, jid: str | None) -> str | None:
    if phone:
        return whatsapp_jid(phone)
    head, _, server = (jid or "").partition("@")
    return whatsapp_jid(head) if server in ("c.us", "s.whatsapp.net") and head.isdigit() else None


class WebIdentities:
    """Who sent each WhatsApp Web message, as one alias per WhatsApp account.

    The phone number wins, whichever message it was seen on; without one the account's own `…@lid` identifier is kept.
    `export:<name>` is only for senders with neither, which means phone-free .txt exports.
    """

    def __init__(self, messages: list[dict]):
        self.phone_of: dict[str, str] = {}      # lid -> phone jid (the newest one seen)
        self.names: dict[str, list[str]] = {}   # alias -> names, oldest first
        incoming = [(m, self.jid(m)) for m in messages if not m["from_me"]]
        for m, jid in incoming:
            phone = _phone_jid(m["phone"], jid)
            if phone and jid and jid.endswith("@lid"):
                self.phone_of[jid] = phone
        by_name: dict[str, set[str]] = {}
        for m, jid in incoming:
            alias, name = self._identified(m, jid), self.name(m)
            if alias and name:
                by_name.setdefault(norm(name), set()).add(alias)
                known = self.names.setdefault(alias, [])
                if name in known:
                    known.remove(name)
                known.append(name)
        self.of_name: dict[str, str] = {}  # a name that belongs to exactly one phone, or else to exactly one lid
        for name, aliases in by_name.items():
            phones = {a for a in aliases if not a.endswith("@lid")}
            if len(phones or aliases) == 1:
                self.of_name[name] = next(iter(phones or aliases))

    @staticmethod
    def jid(m: dict) -> str | None:
        return m["sender_jid"] or (m["chat_jid"] if m["chat_type"] == "dm" else None)

    @staticmethod
    def name(m: dict) -> str | None:
        name = clean_name(m["chat"] if m["chat_type"] == "dm" else m["sender"])
        return None if is_jid(name) else name

    def _identified(self, m: dict, jid: str | None) -> str | None:
        phone = _phone_jid(m["phone"], jid) or self.phone_of.get(jid or "")
        return phone or (jid if jid and jid.endswith("@lid") else None)

    def sender(self, m: dict) -> tuple[str, str]:
        """(alias, display name) of an incoming message."""
        jid = self.jid(m)
        alias, name = self._identified(m, jid), self.name(m)
        shown = name or (self.names.get(alias or "") or [None])[-1] or jid or m["chat"]
        return alias or self.for_name(shown), shown

    def for_name(self, name: str) -> str:
        return self.of_name.get(norm(name), f"export:{name}")


def _alias_owner(conn, alias: str) -> int | None:
    row = conn.execute("SELECT person_id FROM person_alias WHERE source_kind='whatsapp' AND alias=?", (alias,)).fetchone()
    return row[0] if row else None


def _join_lids(conn, batch: Batch, who: WebIdentities) -> None:
    """A `…@lid` whose phone is known is the person with that phone. One made before the phone was known is merged."""
    for lid, phone in sorted(who.phone_of.items()):
        name = (who.names.get(phone) or [phone])[-1]
        pid, old = batch.person(phone, name, "whatsapp"), _alias_owner(conn, lid)
        if old is None:
            conn.execute("INSERT INTO person_alias (person_id, source_kind, alias, name) VALUES (?,'whatsapp',?,?)",
                         (pid, lid, name))
        elif old != pid:
            others = conn.execute("SELECT count(*) FROM person_alias WHERE person_id=? AND NOT (source_kind='whatsapp' "
                                  "AND (alias LIKE '%@lid' OR alias LIKE 'export:%'))", (old,)).fetchone()[0]
            if others:  # the account moved to a new number: the old number keeps its own person
                conn.execute("UPDATE person_alias SET person_id=? WHERE source_kind='whatsapp' AND alias=?", (pid, lid))
                continue
            conn.execute("UPDATE OR IGNORE event_person SET person_id=? WHERE person_id=?", (pid, old))
            conn.execute("UPDATE person_alias SET person_id=? WHERE person_id=?", (pid, old))
            conn.execute("DELETE FROM person WHERE id=?", (old,))
    batch._person_cache.clear()


def _settle_names(conn, who: WebIdentities, used: set[str]) -> None:
    """Show each account's newest name, and retire `export:<name>` people that now have a real identity.

    `alias_moved` remembers where such a name went, so a match decision made on it still applies."""
    conn.execute("CREATE TABLE IF NOT EXISTS alias_moved (source_kind TEXT NOT NULL, old_alias TEXT NOT NULL, "
                 "alias TEXT NOT NULL, PRIMARY KEY (source_kind, old_alias))")
    owners: dict[str, set[str]] = {}
    for alias, names in who.names.items():
        if (pid := _alias_owner(conn, alias)) is None:
            continue
        conn.execute("UPDATE person_alias SET name=? WHERE source_kind='whatsapp' AND alias=?", (names[-1], alias))
        if not conn.execute("SELECT 1 FROM person_alias WHERE person_id=? AND source_kind<>'whatsapp'", (pid,)).fetchone():
            conn.execute("UPDATE person SET display_name=? WHERE id=?", (names[-1], pid))
        for name in names:
            owners.setdefault(f"export:{name}", set()).add(alias)
    for old, aliases in owners.items():
        if old in used:
            conn.execute("DELETE FROM alias_moved WHERE source_kind='whatsapp' AND old_alias=?", (old,))
        else:
            # Only an account without a phone was ever filed under its name, so a namesake with a phone does not count.
            # A name two such accounts share says nothing about either.
            candidates = {a for a in aliases if a.endswith("@lid")} or aliases
            if len(candidates) == 1:
                conn.execute("INSERT OR REPLACE INTO alias_moved VALUES ('whatsapp',?,?)", (old, next(iter(candidates))))
    stale = [(pid, alias) for pid, alias in conn.execute(
        "SELECT person_id, alias FROM person_alias WHERE source_kind='whatsapp' AND alias LIKE 'export:%'") if alias not in used]
    for pid, alias in stale:
        conn.execute("DELETE FROM person_alias WHERE source_kind='whatsapp' AND alias=?", (alias,))
        conn.execute("DELETE FROM person WHERE id=? AND id NOT IN (SELECT person_id FROM person_alias) "
                     "AND id NOT IN (SELECT person_id FROM event_person)", (pid,))


def ingest_whatsapp(conn, folder: Path, me: set[str] = frozenset()) -> dict:
    batch = Batch(conn, "whatsapp-export", folder, IMPORTER)
    drop_other_snapshots(conn, "whatsapp-export", batch.source_id)
    stats = {"chats": 0, "messages": 0, "skipped_system": 0, "web_messages": 0, "deduped_exports": 0}
    mine = {norm(n) for n in me}

    web_messages = load_web_messages(folder)
    seen_chats: set[str] = set()
    web_keys: Counter[tuple[str, str, str]] = Counter()
    who = WebIdentities(web_messages)
    used: set[str] = set()  # `export:<name>` aliases this import still needs
    _join_lids(conn, batch, who)

    def link(eid: int, alias: str, name: str, kind: str) -> None:
        if alias.startswith("export:"):
            used.add(alias)
        batch.link_person(eid, batch.person(alias, name, "whatsapp"), "counterpart" if kind == "dm" else "sender")

    for wm in web_messages:
        ts = dt.datetime.fromtimestamp(wm["t"], tz=DEFAULT_TZ)
        chat = wm["chat"]
        kind = wm["chat_type"]
        from_me = bool(wm["from_me"])
        sender = wm["sender"] or (None if from_me else chat)
        seen_chats.add(norm(chat))

        minute_key = ts.replace(second=0, microsecond=0).isoformat()
        text_key = _wa_dedupe_text(wm["text"], wm["type"])
        web_keys[(norm(chat), minute_key, text_key)] += 1
        if wm["type"] == "media" and wm["text"] and not wm["text"].startswith("["):
            web_keys[(norm(chat), minute_key, " ".join(wm["text"].translate(_INVISIBLE).split()))] += 1

        eid = batch.event(
            f"waweb:{wm['id']}", "whatsapp", ts, title=chat,
            tz_offset_min=int(ts.utcoffset().total_seconds() // 60),
            body=wm["text"],
            payload={
                "chat": chat,
                "chat_type": kind,
                "chat_jid": wm["chat_jid"],
                "from_me": from_me,
                "sender": sender,
                "type": wm["type"],
                "source_tag": "whatsapp-web",
            },
        )
        if not from_me:
            link(eid, *who.sender(wm), kind)
        stats["messages"] += 1
        stats["web_messages"] += 1

    for chat, messages in sorted(whatsapp_chats(folder).items()):
        senders = Counter(m["sender"] for m in messages if m["sender"])
        kind = "group" if len(senders) > 2 else "dm"
        own = {s for s in senders if norm(s) in mine}
        if kind == "dm" and not own:  # the other side's name is the chat's; the remaining sender is you
            theirs = {s for s in senders if norm(s) == norm(chat) or norm(chat) in norm(s) or norm(s) in norm(chat)}
            rest = set(senders) - theirs
            own = rest if theirs and len(rest) == 1 else set()
        seen_chats.add(norm(chat))
        seen: dict[str, int] = {}
        for m in sorted(messages, key=lambda x: x["t"]):
            if m["sender"] is None:
                stats["skipped_system"] += 1
                continue
            low = m["text"].lower()
            media = low.startswith("<") and low in _MEDIA or any(low.endswith(x) for x in _MEDIA)
            deleted = low in _DELETED
            msg_type = "media" if media else "deleted" if deleted else "text"
            body = "[medya]" if media and low in _MEDIA else ("[silinmiş mesaj]" if deleted else m["text"])
            minute_key = m["t"].replace(second=0, microsecond=0).isoformat()
            dkey = (norm(chat), minute_key, _wa_dedupe_text(body, msg_type))
            if web_keys.get(dkey, 0) > 0:
                web_keys[dkey] -= 1
                stats["deduped_exports"] += 1
                continue
            digest = hashlib.sha1(f"{m['sender']}\0{m['text']}".encode()).hexdigest()[:10]
            ext = f"{chat}/{m['t'].isoformat()}/{digest}"
            seen[ext] = seen.get(ext, 0) + 1
            if seen[ext] > 1:
                ext += f"#{seen[ext]}"
            from_me = m["sender"] in own if own else None
            eid = batch.event(
                ext, "whatsapp", m["t"], title=chat, tz_offset_min=int(m["t"].utcoffset().total_seconds() // 60),
                body=body,
                payload={"chat": chat, "chat_type": kind, "chat_jid": f"export:{chat}", "from_me": from_me,
                         "sender": m["sender"], "type": msg_type})
            if not from_me:
                person = chat if kind == "dm" else m["sender"]
                link(eid, who.for_name(person), person, kind)
            stats["messages"] += 1
    _settle_names(conn, who, used)
    stats["chats"] = len(seen_chats)
    return stats


# ------------------------------------------------------------------ mail
def _snippet(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError, AssertionError):
        return ""
    if part.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", text))
    return " ".join(text.split())[:SNIPPET]


def _addresses(*headers) -> list[tuple[str, str]]:
    return [(n.strip(), a.strip().lower()) for n, a in getaddresses([str(h) for h in headers if h]) if "@" in a]


def _thread_id(msg) -> str | None:
    if msg["X-GM-THRID"]:
        return str(msg["X-GM-THRID"]).strip() or None
    refs = _MSG_ID.findall(str(msg["References"] or ""))
    if refs:
        return refs[0]
    reply = _MSG_ID.findall(str(msg["In-Reply-To"] or ""))
    if reply:
        return reply[0]
    mid = _MSG_ID.findall(str(msg["Message-ID"] or ""))
    return mid[0] if mid else None


def _proton_metadata_labels(eml_path: Path) -> list[str]:
    meta_path = eml_path.with_suffix(".metadata.json")
    if not meta_path.is_file():
        return []
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    payload = raw.get("Payload") if isinstance(raw, dict) and isinstance(raw.get("Payload"), dict) else raw
    if not isinstance(payload, dict):
        return []
    ids = payload.get("LabelIDs") or payload.get("labels") or []
    out: list[str] = []
    for item in ids:
        mapped = _PROTON_LABELS.get(str(item), str(item))
        if mapped not in ("5", "ALL_MAIL") and mapped not in out:
            out.append(mapped)
    return out


def _ingest_mail_records(batch: Batch, account: str, records: list[tuple], mine: set[str], stats: dict) -> None:
    seen = set()
    for ident, when, labels, msg, snippet in records:
        if ident in seen:
            continue
        seen.add(ident)
        lower_labels = {x.lower() for x in labels}
        senders = {addr for _, addr in _addresses(msg["From"])}
        out = "sent" in lower_labels or bool(senders & mine)
        if out and "sent" not in lower_labels:
            labels = [*labels, "SENT"]
        to = ", ".join(str(x) for x in (msg["To"], msg["Cc"]) if x)
        body = "\n".join(x for x in (msg["From"] and f"Kimden: {msg['From']}", to and f"Kime: {to}", snippet) if x)
        eid = batch.event(ident, "email", when, title=str(msg["Subject"] or "") or None, body=body or None,
                          payload={"account": account, "from": str(msg["From"] or "") or None, "to": to or None,
                                   "labels": labels, "thread": _thread_id(msg),
                                   "direction": "out" if out else "in"})
        for name, addr in (_addresses(msg["To"], msg["Cc"]) if out else _addresses(msg["From"])):
            if addr not in mine:
                batch.link_person(eid, batch.person(addr, name or addr, "email"), "recipient" if out else "sender")
        stats["emails"] += 1


def ingest_mail(conn, folder: Path, me: set[str] = frozenset()) -> dict:
    stats = {"emails": 0, "skipped": 0}
    base_mine = {a.lower() for a in me if "@" in a}
    for path in sorted(folder.glob("*.mbox")):
        batch = Batch(conn, "gmail-takeout", path, IMPORTER)
        records, sent_from = [], Counter()
        box = mailbox.mbox(path)
        for key in box.iterkeys():
            try:
                msg = message_from_bytes(box.get_bytes(key), policy=policy.default)
                when = parsedate_to_datetime(str(msg["Date"]))
            except (TypeError, ValueError, IndexError):
                stats["skipped"] += 1
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            labels = [x.strip() for x in str(msg["X-Gmail-Labels"] or "").split(",") if x.strip()]
            if SKIP_LABELS & {x.lower() for x in labels}:
                stats["skipped"] += 1
                continue
            sender = _addresses(msg["From"])
            if "sent" in {x.lower() for x in labels} and sender:
                sent_from[sender[0][1]] += 1
            ident = str(msg["Message-ID"] or "").strip("<> ") or hashlib.sha1(
                f"{msg['From']}{msg['Date']}{msg['Subject']}".encode()).hexdigest()
            records.append((ident, when, labels, msg, _snippet(msg)))
        mine = base_mine | set(sent_from) | ({path.stem.lower()} if "@" in path.stem else set())
        _ingest_mail_records(batch, path.stem, records, mine, stats)

    # Folder-based .eml exports (e.g., Proton Mail Export Tool under mail/<account>/**/*.eml)
    eml_groups: dict[str, tuple[Path, list[Path]]] = {}
    for eml_path in sorted(folder.rglob("*.eml")):
        rel = eml_path.relative_to(folder)
        if len(rel.parts) >= 2:
            account = rel.parts[0]
            root_path = folder / account
        else:
            account = folder.name
            root_path = folder
        eml_groups.setdefault(account, (root_path, []))[1].append(eml_path)
    for account, (root_path, eml_paths) in sorted(eml_groups.items()):
        batch = Batch(conn, "mail-export", root_path, IMPORTER)
        records, sent_from = [], Counter()
        for eml_path in eml_paths:
            try:
                msg = message_from_bytes(eml_path.read_bytes(), policy=policy.default)
                when = parsedate_to_datetime(str(msg["Date"]))
            except (OSError, TypeError, ValueError, IndexError):
                stats["skipped"] += 1
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            labels = _proton_metadata_labels(eml_path)
            origin = str(msg["X-Pm-Origin"] or "").strip().lower()
            if origin == "sent" and "SENT" not in labels:
                labels.append("SENT")
            elif origin == "draft" and "DRAFT" not in labels:
                labels.append("DRAFT")
            if SKIP_LABELS & {x.lower() for x in labels}:
                stats["skipped"] += 1
                continue
            sender = _addresses(msg["From"])
            if "sent" in {x.lower() for x in labels} and sender:
                sent_from[sender[0][1]] += 1
            ident = str(msg["Message-ID"] or "").strip("<> ") or hashlib.sha1(
                f"{eml_path.name}{msg['From']}{msg['Date']}{msg['Subject']}".encode()).hexdigest()
            records.append((ident, when, labels, msg, _snippet(msg)))
        mine = base_mine | set(sent_from) | ({account.lower()} if "@" in account else set())
        _ingest_mail_records(batch, account, records, mine, stats)
    return stats


# ------------------------------------------------------------------ contacts
def parse_vcards(text: str) -> list[dict]:
    """vCard 2.1/3.0/4.0 cards as {uid, name, phones, emails}."""
    text = re.sub(r"\r?\n[ \t]", "", text)
    cards = []
    for block in re.findall(r"BEGIN:VCARD(.*?)END:VCARD", text, re.S | re.I):
        card = {"uid": None, "name": None, "org": None, "phones": [], "emails": []}
        for line in block.strip().splitlines():
            head, sep, value = line.partition(":")
            if not sep:
                continue
            name, *params = head.split(";")
            name = name.split(".")[-1].upper()
            if any("QUOTED-PRINTABLE" in p.upper() for p in params):
                value = quopri.decodestring(value.encode()).decode("utf-8", errors="replace")
            value = value.strip()
            if name == "FN" and value:
                card["name"] = value
            elif name == "N" and not card["name"]:
                card["name"] = " ".join(p for p in value.split(";")[1::-1] if p).strip() or None
            elif name == "ORG" and value:
                card["org"] = value.replace(";", " ").strip()
            elif name == "UID":
                card["uid"] = value
            elif name == "TEL":
                n = e164(value)
                if n and n not in card["phones"]:
                    card["phones"].append(n)
            elif name == "EMAIL" and "@" in value and value.lower() not in card["emails"]:
                card["emails"].append(value.lower())
        cards.append(card)
    return cards


def ingest_contacts(conn, folder: Path) -> dict:
    """Same aliases as CFV's iPhone contacts importer: the card itself, E.164 phone, WhatsApp JID, e-mail."""
    cards = [c for p in sorted(folder.glob("*.vcf")) for c in parse_vcards(p.read_text(encoding="utf-8-sig", errors="replace"))]
    owners = Counter(n for c in cards for n in c["phones"])
    shared = {n for n, k in owners.items() if k > 1}
    mail_owners = Counter(e for c in cards for e in c["emails"])
    shared_mail = {e for e, k in mail_owners.items() if k > 1}
    # A card that names two existing people (the number's WhatsApp person, the address's e-mail person) says they
    # are one. Merging them here could not be undone in the UI, so record the link for matching (cfv_site.match).
    conn.execute("CREATE TABLE IF NOT EXISTS contact_link (card TEXT NOT NULL, source_kind TEXT NOT NULL, "
                 "alias TEXT NOT NULL, PRIMARY KEY (card, source_kind, alias))")
    stats = {"contacts": 0, "new_persons": 0, "matched_existing": 0, "linked": 0}

    def owner(kind, alias):
        row = conn.execute("SELECT person_id FROM person_alias WHERE source_kind=? AND alias=?", (kind, alias)).fetchone()
        return row[0] if row else None

    for card in cards:
        phones = [n for n in card["phones"] if n not in shared]
        name = card["name"] or card["org"] or (phones[0] if phones else card["emails"][0] if card["emails"] else None)
        if not name:
            continue
        key = card["uid"] or "vcf:" + hashlib.sha1(f"{name}{phones}{card['emails']}".encode()).hexdigest()[:12]
        aliases = [("contacts", key)] + [a for n in phones for a in (("whatsapp", whatsapp_jid(n)), ("phone", n))]
        aliases += [("email", e) for e in card["emails"] if e not in shared_mail]
        found = {a: owner(*a) for a in aliases}
        existing = [p for p in found.values() if p is not None]
        stats["contacts"] += 1
        if found[("contacts", key)] is not None:
            pid = found[("contacts", key)]
        elif existing:
            pid = existing[0]
            stats["matched_existing"] += 1
        else:
            pid = conn.execute("INSERT INTO person (display_name) VALUES (?)", (name,)).lastrowid
            stats["new_persons"] += 1
        for (kind, alias), p in found.items():
            if p is None:
                conn.execute("INSERT INTO person_alias (person_id, source_kind, alias, name) VALUES (?,?,?,?)",
                             (pid, kind, alias, name))
            elif p != pid and kind != "contacts":
                stats["linked"] += conn.execute("INSERT OR IGNORE INTO contact_link VALUES (?,?,?)",
                                                (key, kind, alias)).rowcount
    return stats


# ------------------------------------------------------------------ entry points
def read_me(folder: Path) -> set[str]:
    path = folder / "me.txt"
    return {x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")} \
        if path.is_file() else set()


def ingest_life(conn, folder: Path, vault: Path | None = None) -> dict:
    """Ingest whatever the life folder holds. Mail goes before contacts so a card joins the person its address made.
    `vault` is where the Strava ledger goes when BRAIN_REPO is not set."""
    me, stats = read_me(folder), {}
    if (folder / "whatsapp").is_dir() and any((folder / "whatsapp").glob("*")):
        stats["whatsapp"] = ingest_whatsapp(conn, folder / "whatsapp", me)
    if (folder / "mail").is_dir() and (any((folder / "mail").glob("*.mbox")) or any((folder / "mail").rglob("*.eml"))):
        stats["mail"] = ingest_mail(conn, folder / "mail", me)
    if (folder / "gmail").is_dir() and any((folder / "gmail").glob("*/messages.jsonl")):
        stats["gmail"] = gmail.ingest(conn, folder / "gmail")
    if (folder / "contacts").is_dir() and any((folder / "contacts").glob("*.vcf")):
        stats["contacts"] = ingest_contacts(conn, folder / "contacts")
    files = sorted((folder / "calendar").glob("*.ics")) if (folder / "calendar").is_dir() else []
    if files:
        stats["calendar"] = calendar_ics.ingest(conn, files)
    if (folder / "github" / "commits.jsonl").is_file():
        stats["github"] = github_source.ingest(conn, folder / "github")
    keep_count = ingest_keep(conn, folder / "keep")
    if keep_count is not None:
        stats["keep"] = keep_count
    exports = {"strava": lambda sub: strava.ingest(conn, sub, vault),
               "youtube-music": lambda sub: youtube_music.ingest(conn, sub),
               "linkedin": lambda sub: linkedin.ingest(conn, sub, me),
               "instagram": lambda sub: instagram.ingest(conn, sub, me)}
    for name, run in exports.items():
        sub = folder / name
        if sub.is_dir() and (result := import_safely(conn, sub, lambda: run(sub))) is not None:
            stats[name] = result
    return stats


_TAKEOUT = ((re.compile(r"(^|/)Calendar/[^/]+\.ics$", re.I), "calendar"),
            (re.compile(r"(^|/)Mail/[^/]+\.mbox$", re.I), "mail"),
            (re.compile(r"(^|/)Contacts/.+\.vcf$", re.I), "contacts"))
_KEEP_TAKEOUT = re.compile(r"(^|/)Keep/[^/]+\.json$", re.I)
_HISTORY_TAKEOUT = re.compile(r"(^|/)YouTube[^/]*/[^/]+/(watch-history|izleme[- ]geçmişi)\.(json|html)$", re.I)


def unpack_takeout(zips: list[Path], folder: Path) -> dict[str, int]:
    """Read the supported personal sources from Takeout archives."""
    counts = Counter()
    keep_notes = []
    for number, path in enumerate(zips):
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if _KEEP_TAKEOUT.search(info.filename):
                    with z.open(info) as src:
                        note = json.load(src)
                    if isinstance(note, dict) and ("textContent" in note or "listContent" in note or "title" in note):
                        keep_notes.append({**note, "exportName": Path(info.filename).name})
                    continue
                if _HISTORY_TAKEOUT.search(info.filename):
                    # Named after the zip: a later export must not overwrite an earlier one's history.
                    dest = folder / "youtube-music" / f"{path.stem}-{Path(info.filename).name}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
                    counts["youtube-music"] += 1
                    continue
                for pattern, target in _TAKEOUT:
                    if pattern.search(info.filename):
                        dest = folder / target / (Path(info.filename).name if number == 0 else f"{number}-{Path(info.filename).name}")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(info) as src, open(dest, "wb") as out:
                            shutil.copyfileobj(src, out)
                        counts[target] += 1
                        break
    if keep_notes:
        save_takeout(folder / "keep", keep_notes)
        counts["keep"] = len(keep_notes)
    return dict(counts)
