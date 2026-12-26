"""LinkedIn's data export: `messages.csv` and `Connections.csv`.

Messages become `linkedin` events and connections `linkedin_connection` events on their day. People get the alias
`linkedin:<profile slug>`; joining them with people from other sources is left to matching. Since 2026-12-20 a
connections export carries only name, profile address and date; email, company and position come from older exports.
Which profile is yours
comes from me.txt (your profile address or name), else the export's Profile.csv, else the profile present in the
most conversations. Message times are UTC.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import io
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ

from .export_files import export_files, merge_files, own_names

SOURCE = "linkedin-export"
IMPORTER = "defter.linkedin@1"
EXPORT = re.compile(r"(^|/)(messages|connections|profile)[^/]*\.csv$", re.I)
MESSAGE_COLUMNS = {"conversation id", "from", "sender profile url", "to", "recipient profile urls", "date", "content"}
CONNECTION_COLUMNS = {"first name", "last name", "url", "connected on"}
_ANONYMOUS = {"", "linkedin member", "linkedin üyesi"}
_MARKUP = re.compile(r"</?(p|br|a|div|span|ul|ol|li|strong|em|b|i)\b[^>]*>", re.I)


def profile(url: str) -> str | None:
    """The slug of a member profile address."""
    parts = urlsplit(url.strip())
    path = unquote(parts.path).strip("/").split("/")
    if parts.netloc.lower().endswith("linkedin.com") and len(path) >= 2 and path[0] == "in" and path[1]:
        return path[1].casefold()
    return None


def alias(url: str, name: str) -> str | None:
    """`linkedin:<slug>`; by name when the export has no address, and nothing for a removed account."""
    if slug := profile(url):
        return f"linkedin:{slug}"
    folded = " ".join(name.split()).casefold()
    return None if folded in _ANONYMOUS else f"linkedin:name:{folded.replace(' ', '-')}"


def _table(text: str, required: set[str], name: str, preamble: bool = False) -> list[dict]:
    """Rows as dicts with lower-case keys. Connections.csv has a few lines of notes above its header."""
    lines = text.splitlines(keepends=True)
    if preamble:
        start = next((i for i, line in enumerate(lines[:10]) if line.lower().startswith("first name,")), 0)
        text = "".join(lines[start:])
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = {(column or "").strip().lower() for column in reader.fieldnames or []}
    if not required <= header:
        raise ValueError(f"{name}: unknown layout, missing the columns {', '.join(sorted(required - header))}")
    return [{(key or "").strip().lower(): (value or "").strip() for key, value in row.items() if key} for row in reader]


def _plain(text: str) -> str:
    """Some messages are stored as HTML."""
    if _MARKUP.search(text):
        text = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", text, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _split(value: str) -> list[str]:
    for separator in (";", "\n", ","):
        if separator in value:
            return [part.strip() for part in value.split(separator)]
    return [value.strip()] if value.strip() else []


def parse_messages(text: str, name: str = "messages.csv") -> list[dict]:
    """Sent messages of one file; drafts and spam are left out."""
    csv.field_size_limit(10_000_000)
    out = []
    for row in _table(text, MESSAGE_COLUMNS, name):
        if row.get("is message draft", "").casefold() in ("yes", "true") or row.get("folder", "").casefold() == "spam":
            continue
        try:
            when = dt.datetime.strptime(row["date"], "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            raise ValueError(f"{name}: unknown date {row['date'][:40]!r}; expected 'YYYY-MM-DD HH:MM:SS UTC'") from None
        urls = _split(row["recipient profile urls"])
        # With one recipient a comma in "To" belongs to the name ("Ada Example, PhD").
        names = [row["to"]] if len(urls) == 1 else _split(row["to"])
        if len(names) != len(urls) and urls:
            names = [""] * len(urls)  # pairing them would give an address to the wrong person
        to = [(alias(url, who), who) for url, who in zip(urls or [""] * len(names), names)]
        out.append({
            "conversation": row["conversation id"], "title": row.get("conversation title", ""), "time": when,
            "sender": (alias(row["sender profile url"], row["from"]), row["from"]), "to": to,
            "text": _plain(row["content"]), "subject": row.get("subject", ""), "folder": row.get("folder", ""),
        })
    return out


def parse_connections(text: str, name: str = "Connections.csv") -> list[dict]:
    out = []
    for row in _table(text, CONNECTION_COLUMNS, name, preamble=True):
        who = f"{row['first name']} {row['last name']}".strip()
        if not who and not row["url"]:
            continue  # a member who hides their profile leaves only the date
        try:
            day = dt.datetime.strptime(row["connected on"], "%d %b %Y").date()
        except ValueError:
            raise ValueError(f"{name}: unknown date {row['connected on'][:40]!r}; expected '30 Jan 2026'") from None
        # None for a column this file does not have, so that it cannot blank what an older export said.
        out.append({"name": who, "alias": alias(row["url"], who), "day": day, "url": row["url"],
                    "email": row.get("email address"), "company": row.get("company"),
                    "position": row.get("position")})
    return out


def read_exports(folder: Path, me: set[str]) -> tuple[list[dict], list[dict], str | None] | None:
    """(messages, connections, your alias) over every export in the folder; None when there is no export."""
    message_files, connection_files, owner_names, found = [], [], [], False
    for _, name, content in export_files(folder, EXPORT):
        found = True
        kind = Path(name).name.lower()
        text = content.decode("utf-8-sig")
        if kind.startswith("messages"):
            # Keyed by profile, not by shown name: a renamed contact must not repeat their messages.
            message_files.append([((m["conversation"], m["time"], m["sender"][0] or m["sender"][1], m["text"]), m)
                                  for m in parse_messages(text, name)])
        elif kind.startswith("connections"):
            connection_files.append([(c["alias"] or c["name"], c) for c in parse_connections(text, name)])
        else:
            owner_names += [f"{row.get('first name', '')} {row.get('last name', '')}".strip()
                            for row in _table(text, {"first name", "last name"}, name)]
    if not found:
        if any(p.suffix.lower() in (".zip", ".csv") for p in folder.iterdir()):
            raise ValueError("no messages.csv or Connections.csv here; drop LinkedIn's data export")
        return None
    messages = [m for group in merge_files(message_files).values() for m in group]
    known: dict[str, dict] = {}
    for key, row in (pair for rows in connection_files for pair in rows):  # oldest export first
        kept = known.setdefault(key, {"email": "", "company": "", "position": ""})
        kept.update({field: value for field, value in row.items() if value is not None})
    connections = list(known.values())
    return messages, connections, _own_alias(messages, me, owner_names) if messages else None


def _own_alias(messages: list[dict], me: set[str], owner_names: list[str]) -> str:
    mine = {f"linkedin:{slug}" for entry in me if (slug := profile(entry if "//" in entry else f"https://{entry}"))}
    threads: dict[str, set] = {}
    names: dict[str, str] = {}
    for message in messages:
        for key, who in (message["sender"], *message["to"]):
            if key:
                threads.setdefault(message["conversation"], set()).add(key)
                if who:
                    names[key] = who
    everyone = set().union(*threads.values()) if threads else set()
    if hit := sorted(mine & everyone):
        return hit[0]
    for wanted in (me, set(owner_names)):
        folded = {" ".join(entry.split()).casefold() for entry in wanted if entry}
        if hit := sorted(key for key, who in names.items() if " ".join(who.split()).casefold() in folded):
            return hit[0]
    if owner := own_names(set(), [], list(threads.values())):
        return owner
    raise ValueError("cannot tell which profile is yours: add your profile address "
                     "(https://www.linkedin.com/in/…) or your name, as LinkedIn shows it, to me.txt")


def ingest(conn, folder: Path, me: set[str] = frozenset()) -> dict | None:
    exports = read_exports(folder, me)
    if exports is None:
        return None
    messages, connections, mine = exports
    batch = Batch(conn, SOURCE, folder, IMPORTER)
    drop_other_snapshots(conn, SOURCE, batch.source_id)

    threads: dict[str, list[dict]] = {}
    for message in messages:
        threads.setdefault(message["conversation"], []).append(message)
    seen: dict[str, int] = {}
    for conversation, thread in sorted(threads.items()):
        others = {}
        for message in thread:
            for key, who in (message["sender"], *message["to"]):
                if key != mine and (key or who):
                    others[key or who] = who or others.get(key or who, "")
        kind = "group" if len(others) > 1 else "dm"
        chat = next((m["title"] for m in thread if m["title"]), "") if kind == "group" else ""
        chat = chat or ", ".join(sorted(filter(None, others.values()))) or "LinkedIn"
        for message in sorted(thread, key=lambda m: (m["time"], m["text"])):
            key, sender = message["sender"]
            from_me = key == mine
            body = message["text"] or "[medya]"
            if message["subject"] and message["subject"] not in body:
                body = f"{message['subject']}\n{body}"
            digest = hashlib.sha1(f"{key or sender}\0{message['text']}".encode()).hexdigest()[:10]
            external = f"{conversation}/{message['time']:%Y-%m-%dT%H:%M:%SZ}/{digest}"
            seen[external] = seen.get(external, 0) + 1
            if seen[external] > 1:
                external += f"#{seen[external]}"
            event = batch.event(
                external, "linkedin", message["time"], title=chat, body=body,
                tz_offset_min=int(message["time"].astimezone(DEFAULT_TZ).utcoffset().total_seconds() // 60),
                payload={"chat": chat, "chat_type": kind, "chat_jid": f"linkedin:{conversation}", "from_me": from_me,
                         "sender": sender or None, "type": "text" if message["text"] else "media",
                         "folder": message["folder"] or None},
            )
            if not from_me:
                if key:
                    batch.link_person(event, batch.person(key, sender or key, "linkedin"),
                                      "counterpart" if kind == "dm" else "sender")
            elif kind == "dm":  # so that a message nobody answered still belongs to its person
                for other, who in message["to"]:
                    if other and other != mine:
                        batch.link_person(event, batch.person(other, who or other, "linkedin"), "counterpart")
    sent = batch.count

    ids: set[str] = set()
    for connection in sorted(connections, key=lambda c: (c["day"], c["name"])):
        external = f"connection/{connection['alias'] or connection['name']}"
        if external in ids or (mine and connection["alias"] == mine):
            continue
        ids.add(external)
        noon = dt.datetime.combine(connection["day"], dt.time(12), DEFAULT_TZ)
        event = batch.event(
            external, "linkedin_connection", noon, time_quality="day", title=connection["name"] or None,
            body=" · ".join(filter(None, (connection["position"], connection["company"]))) or None,
            payload={key: connection[key] or None for key in ("company", "position", "email", "url")},
        )
        if connection["alias"]:
            batch.link_person(event, batch.person(connection["alias"], connection["name"] or connection["alias"],
                                                  "linkedin"), "connection")
    return {"messages": sent, "chats": len(threads), "connections": len(ids)}
