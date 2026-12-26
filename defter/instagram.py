"""Instagram direct messages from Meta's "Download your information" export in JSON.

Reads `messages/{inbox,message_requests,archived_threads,filtered_threads}/<thread>/message_N.json`. Meta writes the
UTF-8 bytes of every string as if each were a character, which is undone here. End-to-end encrypted, vanish-mode and
unsent messages may be missing from the export itself.

The export gives no usernames. A one-to-one chat's person gets `instagram:<handle>`, the handle being the thread
folder's name without its number; where that is not usable (a removed account) it is `instagram:t:<thread number>`.
Which participant is you comes from me.txt, else the export's personal information, else who is in the most threads.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ

from .export_files import export_files, merge_files, own_names

SOURCE = "instagram-export"
IMPORTER = "defter.instagram@1"
EXPORT = re.compile(r"(?:(^|/)messages/(?:inbox|message_requests|archived_threads|filtered_threads)/([^/]+)/"
                    r"message_\d+|(^|/)personal_information)\.json$", re.I)
_REMOVED = {"", "instagramuser", "instagramkullanıcısı", "instagramkullanicisi"}
_NOTICE = re.compile(r"^(Liked a message|Reacted .{1,20} to your message)\s*$", re.I)
_ATTACHED = re.compile(r"sent an attachment\.?$", re.I)
_MEDIA = ("photos", "videos", "audio_files", "gifs", "files", "sticker")


def fix(value):
    """Undo Meta's Latin-1 escaping, in every string of a parsed JSON value. Text that is already right is kept."""
    if isinstance(value, str):
        try:
            return value.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return value
    if isinstance(value, list):
        return [fix(item) for item in value]
    if isinstance(value, dict):
        return {fix(key): fix(item) for key, item in value.items()}
    return value


def parse_thread(text: str, name: str = "message_1.json") -> tuple[list[str], str, list[dict]]:
    """(participant names, title, messages) of one file; ValueError for an unknown layout."""
    try:
        data = fix(json.loads(text))
        participants = [p["name"] for p in data["participants"]]
        messages = []
        for raw in data["messages"]:
            content = (raw.get("content") or "").strip()
            share = raw.get("share") or {}
            shared = share.get("link") or share.get("share_text") or ""
            media = any(raw.get(key) for key in _MEDIA)
            if raw.get("is_unsent"):
                kind, content = "deleted", "[silinmiş mesaj]"
            elif "call_duration" in raw:
                kind, content = "call", "[arama]"
            elif shared:
                note = "" if _ATTACHED.search(content) else content
                kind, content = "share", "\n".join(filter(None, (note, f"[paylaşım] {shared}")))
            elif media or _ATTACHED.search(content):
                kind, content = "media", "[medya]"
            elif not content or _NOTICE.match(content):
                continue  # reaction notices and empty system lines are not messages
            else:
                kind = "text"
            messages.append({
                "sender": raw["sender_name"], "ms": int(raw["timestamp_ms"]), "text": content, "type": kind,
                "reactions": [{"actor": r.get("actor"), "reaction": r.get("reaction")}
                              for r in raw.get("reactions") or []],
            })
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"{name}: unknown layout ({type(exc).__name__}: {str(exc)[:80]})") from exc
    return participants, data.get("title") or "", messages


def owner_names(text: str) -> list[str]:
    """Name and username from personal_information.json, where its keys are the English ones."""
    try:
        fields = fix(json.loads(text))["profile_user"][0]["string_map_data"]
        return [fields[key]["value"] for key in ("Name", "Username") if fields.get(key, {}).get("value")]
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        return []


def read_exports(folder: Path, me: set[str]) -> tuple[dict[str, dict], str] | None:
    """(threads by thread number, your name) over every export in the folder; None when there is no export.

    A renamed contact changes the folder's name but not its number, so the number is the thread's identity and the
    newest file says who is in it."""
    threads: dict[str, dict] = {}
    files: dict[str, list] = {}
    owners: list[str] = []
    for _, name, content in export_files(folder, EXPORT):
        match = EXPORT.search(name)
        if match[2] is None:
            owners += owner_names(content.decode("utf-8-sig"))
            continue
        participants, title, messages = parse_thread(content.decode("utf-8-sig"), name)
        handle, _, number = match[2].rpartition("_")
        if not handle or not number.isdigit():
            handle = number = match[2]
        thread = threads.setdefault(number, {"title": ""})
        thread.update(folder=match[2], handle=handle.casefold(), participants=set(participants),
                      title=title or thread["title"])
        files.setdefault(number, []).append([((m["ms"], m["text"]), m) for m in messages])
    if not threads:
        if any(p.suffix.lower() in (".zip", ".json", ".html") for p in folder.rglob("*")):
            raise ValueError("no messages/*/message_1.json here; request the Instagram export as JSON, not HTML")
        return None
    for number, thread in threads.items():
        thread["messages"] = [m for group in merge_files(files[number]).values() for m in group]
    mine = own_names(me, owners, [t["participants"] for t in threads.values()])
    if mine is None:
        raise ValueError("cannot tell which participant is you: add your Instagram display name to me.txt")
    return threads, mine


def aliases(threads: dict[str, dict], mine: str) -> dict[str, str]:
    """The other person's alias, by the number of each one-to-one thread."""
    direct = {number: thread for number, thread in threads.items()
              if len(thread["participants"]) <= 2 and len(thread["participants"] - {mine}) == 1}
    shared = Counter(thread["handle"] for thread in direct.values())
    out = {}
    for number, thread in direct.items():
        if thread["handle"] in _REMOVED:
            out[number] = f"instagram:t:{number}"
        else:  # two people can share a display name; their folders still differ
            out[number] = f"instagram:{thread['folder'].casefold() if shared[thread['handle']] > 1 else thread['handle']}"
    return out


def ingest(conn, folder: Path, me: set[str] = frozenset()) -> dict | None:
    exports = read_exports(folder, me)
    if exports is None:
        return None
    threads, mine = exports
    batch = Batch(conn, SOURCE, folder, IMPORTER)
    drop_other_snapshots(conn, SOURCE, batch.source_id)
    direct = aliases(threads, mine)
    # A group member with a one-to-one chat of their own is the same person.
    known = {name: alias for number, alias in direct.items() for name in threads[number]["participants"] - {mine}}
    seen: dict[str, int] = {}
    for number, thread in sorted(threads.items()):
        others = sorted(thread["participants"] - {mine})
        kind = "dm" if number in direct else "group"
        chat = thread["title"] or ", ".join(others) or "Instagram"
        for message in sorted(thread["messages"], key=lambda m: (m["ms"], m["text"])):
            when = dt.datetime.fromtimestamp(message["ms"] / 1000, dt.timezone.utc)
            sender, from_me = message["sender"], message["sender"] == mine
            digest = hashlib.sha1(message["text"].encode()).hexdigest()[:10]
            external = f"{number}/{message['ms']}/{digest}"
            seen[external] = seen.get(external, 0) + 1
            if seen[external] > 1:
                external += f"#{seen[external]}"
            event = batch.event(
                external, "instagram", when, title=chat, body=message["text"],
                tz_offset_min=int(when.astimezone(DEFAULT_TZ).utcoffset().total_seconds() // 60),
                payload={"chat": chat, "chat_type": kind, "chat_jid": f"instagram:{number}", "from_me": from_me,
                         "sender": sender, "type": message["type"], "reactions": message["reactions"] or None},
            )
            if kind == "dm":
                batch.link_person(event, batch.person(direct[number], others[0], "instagram"), "counterpart")
            elif not from_me:
                alias = known.get(sender) or f"instagram:name:{'-'.join(sender.casefold().split())}"
                batch.link_person(event, batch.person(alias, sender, "instagram"), "sender")
    return {"messages": batch.count, "chats": len(threads)}
