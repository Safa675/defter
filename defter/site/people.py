"""People tab: who matters right now, when you last spoke, and which filed records mention them.

Nobody curates the list. A person is on it when both of you wrote (a WhatsApp chat or e-mail both ways), ranked by how
recent and how frequent that was plus how often filed records (`brain_note`) mention them. Newsletters, companies and
people who only share a group with you never had such an exchange, or are recognised by their name and address.
Everything is computed from the timeline database on this machine; nothing is sent anywhere.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import threading
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from defter.site import match, names
from defter.site.record_search import source_key
from defter.timeline import db

LIMIT = 20
WINDOW = 120       # days of contact that count for the list
HALF_LIFE = 30.0   # days after which a contact or a mention weighs half
MENTION_WEIGHT = 1.5
NAMESAKE_DAYS = 365
RECORDS = 12

# Whole words of a folded name that belong to a business, a service or a list, never to a person.
COMPANY_WORDS = frozenset("""
ltd sti san tic anonim limited inc llc gmbh corp company holding group grup group's official resmi
destek musteri hizmetleri hizmet iletisim bilgi bildirim kampanya duyuru haber bulten
support team service services sales billing newsletter news digest noreply notification notifications alerts
banka bankasi bank sigorta kargo lojistik market magaza store shop otel hotel restoran restaurant cafe kafe
eczane eczanesi klinik klinigi hastane hastanesi hospital clinic universitesi university okulu academy akademi
belediyesi belediye mudurlugu bakanligi vakfi dernegi kulubu club gym fitness studio agency ajans medya media
emlak otomotiv oto servis servisi kuafor barber noterligi muhasebe danismanlik consulting software yazilim teknoloji
technologies labs platform app community hackathon jobs careers recruiting talent ventures capital foundation
apparel giyim malzemeleri mobilya insaat mimarlik turizm nakliyat matbaa
bigg kosgeb tubitak teknopark teknokent kulucka girisim girisimcilik programi program fonu fund merkezi ofisi
""".split())
FREE_MAIL = frozenset("gmail googlemail outlook hotmail live msn yahoo icloud me mac proton protonmail pm yandex gmx".split())
# Shops and mailing lists write from these platforms, whatever name they show.
SENDER_PLATFORMS = frozenset("""
myikas ikas shopify myshopify shopifyemail ticimax ideasoft tsoft mailchimp mailchimpapp mcsv sendgrid mailgun klaviyo
hubspot hubspotemail substack beehiiv intercom zendesk freshdesk
""".split())
# First names that are also ordinary words: a record mentions such a person only by the full name.
COMMON_WORDS = frozenset("""
can will may mark art bill grant ray sun rose hope chase max drew dean guy rich pat sue penny april june summer
deniz umut ada su nehir gunes yagmur toprak doga baris savas ozgur sevgi mutlu ay gul asker onur ferah eser arda anne
baba abi abla usta hoca hocam kardes kanka amca teyze dayi hala patron
""".split())


@dataclass
class Contact:
    """What passed between you and one person, without groups."""
    days: dict[str, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0]))  # day → [in, out]
    last: tuple | None = None  # (start_utc, event id, channel, direction)

    def add(self, day: str, start: str, eid: int, channel: str, out: bool) -> None:
        self.days[day][out] += 1
        if self.last is None or (start, eid) > self.last[:2]:
            self.last = (start, eid, channel, "out" if out else "in")

    def both_ways(self, since: str = "") -> bool:
        rows = [v for d, v in self.days.items() if d >= since]
        return any(r[0] for r in rows) and any(r[1] for r in rows)


def contacts(conn: sqlite3.Connection, model) -> dict[str, Contact]:
    """Direct WhatsApp, LinkedIn and Instagram messages and e-mails per person, in and out."""
    out: dict[str, Contact] = defaultdict(Contact)
    chat_owner: dict[str, str] = {}
    mine: list[tuple] = []
    for eid, start, day, chat, from_me, pid in conn.execute(
            "SELECT e.id, e.start_utc, e.local_date, json_extract(e.payload, '$.chat_jid'), "
            "json_extract(e.payload, '$.from_me'), ep.person_id FROM event e "
            "LEFT JOIN event_person ep ON ep.event_id = e.id "
            "WHERE e.kind = 'whatsapp' AND json_extract(e.payload, '$.chat_type') = 'dm'"):
        cid = model.canon_of_person.get(pid)
        if from_me:
            mine.append((eid, start, day, chat))
        elif cid is not None:
            chat_owner[chat] = cid
            out[cid].add(day, start, eid, "whatsapp", False)
    for eid, start, day, chat in mine:
        cid = chat_owner.get(chat) or model.canon_of_key.get(("whatsapp", chat))
        if cid is not None:
            out[cid].add(day, start, eid, "whatsapp", True)
    for eid, start, day, direction, pid in conn.execute(
            "SELECT e.id, e.start_utc, e.local_date, json_extract(e.payload, '$.direction'), ep.person_id "
            "FROM event e JOIN event_person ep ON ep.event_id = e.id WHERE e.kind = 'email'"):
        cid = model.canon_of_person.get(pid)
        if cid is not None:
            out[cid].add(day, start, eid, "email", direction == "out")
    # These two importers link the other person to your own messages as well, so no chat owner has to be looked up.
    for eid, start, day, channel, from_me, pid in conn.execute(
            "SELECT e.id, e.start_utc, e.local_date, e.kind, json_extract(e.payload, '$.from_me'), ep.person_id "
            "FROM event e JOIN event_person ep ON ep.event_id = e.id "
            "WHERE e.kind IN ('linkedin', 'instagram') AND json_extract(e.payload, '$.chat_type') = 'dm'"):
        cid = model.canon_of_person.get(pid)
        if cid is not None:
            out[cid].add(day, start, eid, channel, bool(from_me))
    return out


def shown(name: str) -> str:
    """A person known only by an address is shown by its first half."""
    return name.split("@", 1)[0] if "@" in name and " " not in name else name


def _words(name: str) -> list[str]:
    if "@" in name:
        return match.email_local_name(name).split()
    return match.norm_name(names.split_tag(name)[0]).replace(".", " ").split()


def is_person(model, cid: str) -> bool:
    """False for yourself, nameless numbers, companies, services and mailing lists."""
    if cid in model.self_cids or (not model.synthetic and cid not in model.human_cids):
        return False
    keys = model.members[cid]
    words = _words(model.name[cid])
    if not any(len(w) > 1 for w in words) or set(words) & COMPANY_WORDS:
        return False
    if re.search(r"\bA\.?\s?Ş\b|[+&|™®]", model.name[cid]):
        return False
    addresses = [k[1] for k in keys if k[0] == "email"]
    only_mail, saved = len(addresses) == len(keys), any(k[0] in ("contacts", "phone") for k in keys)
    if addresses and all(map(match.role_address, addresses)) and (only_mail or len(words) == 1):
        return False
    if "@" in model.name[cid]:
        return True
    flat = "".join(words)
    for address in addresses:  # "Acme Shop <hi@acme.example>" is the company, not a person
        parts = address.rpartition("@")[2].split(".")
        label = parts[-3] if len(parts) > 2 and len(parts[-2]) <= 3 else parts[-2] if len(parts) > 1 else parts[0]
        label = match.norm_name(label).replace(" ", "")
        if not saved and label in SENDER_PLATFORMS:
            return False
        if len(label) > 2 and label not in FREE_MAIL and not saved and (label in flat if only_mail else label == flat):
            return False
    return True


class Mentions:
    """Filed records that name a person. A first name counts only when nobody else you talk to has it."""

    def __init__(self, model, talk: dict[str, Contact], today: str):
        self.m = model
        since = _back(today, NAMESAKE_DAYS)
        self.first: dict[str, set[str]] = defaultdict(set)
        for cid, c in talk.items():
            if c.both_ways() and max(c.days) >= since and is_person(model, cid):
                for full in self._names(cid):
                    self.first[full[0]].add(cid)

    def _names(self, cid: str) -> list[list[str]]:
        found = []
        for k in self.m.members[cid]:
            al = self.m.aliases[k]
            words = _words(al.name) if al.norm and "@" not in al.name else []
            if words and words not in found:
                found.append(words)
        return found

    def of(self, conn: sqlite3.Connection, cid: str) -> dict[int, str]:
        """event id → day."""
        out: dict[int, str] = {}
        for words in self._names(cid):
            if len(words) > 1:
                out.update(self._search(conn, words))
            word = words[0]
            if len(word) > 2 and word not in COMMON_WORDS and self.first.get(word) == {cid}:
                out.update(self._search(conn, [word]))
        return out

    @staticmethod
    def _search(conn: sqlite3.Connection, words: list[str]) -> dict[int, str]:
        phrase = '"' + " ".join(words) + '"'
        rows = conn.execute(
            "SELECT e.id, e.local_date, coalesce(e.title, '') || char(10) || coalesce(e.body, '') FROM event_fts f "
            "JOIN event e ON e.id = f.rowid WHERE event_fts MATCH ? AND e.kind = 'brain_note'", (db.fold_tr(phrase),))
        return {eid: day for eid, day, text in rows if _named(text, words)}


def _named(text: str, words: list[str]) -> bool:
    """The words stand in the text as a name: each one capitalised ("Ada Nehir", "Ada'yla")."""
    tokens = re.findall(r"[^\W\d_]+", text)
    folded = [match.norm_name(t) for t in tokens]
    n = len(words)
    return any(folded[i:i + n] == words and all(t[0].isupper() for t in tokens[i:i + n]) for i in range(len(tokens) - n + 1))


def _back(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) - dt.timedelta(days=days)).isoformat()


def _decay(day: str, today: str) -> float:
    age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(day)).days
    return 0.5 ** (max(age, 0) / HALF_LIFE)


def last_contact(conn: sqlite3.Connection, c: Contact) -> dict | None:
    if c.last is None:
        return None
    _, eid, channel, direction = c.last
    return {**link(conn, eid), "channel": channel, "direction": direction}


def link(conn: sqlite3.Connection, eid: int) -> dict:
    """What the page needs to open a record: its row, its stable key and its day."""
    r = conn.execute("SELECT e.id, e.external_id, e.kind, e.title, e.local_date, e.start_utc, s.kind AS source_kind, s.raw_path "
                     "FROM event e JOIN source s ON s.id = e.source_id WHERE e.id = ?", (eid,)).fetchone()
    return {"event": r["id"], "key": source_key(r), "kind": r["kind"], "day": r["local_date"], "at": r["start_utc"]}


class Directory:
    """The list for one snapshot of the database and the decisions."""

    def __init__(self, conn: sqlite3.Connection, model, today: str):
        self.today = today
        self.talk = contacts(conn, model)
        self.mentions = Mentions(model, self.talk, today)
        since = _back(today, WINDOW)
        ranked = []
        for cid, c in self.talk.items():
            if not c.both_ways() or not is_person(model, cid):
                continue
            recent = {d: n for d, n in c.days.items() if since <= d <= today}
            exchange = sum(_decay(d, today) * (1 + min(n)) ** 0.5 for d, n in recent.items()) if c.both_ways(since) else 0.0
            named = self.mentions.of(conn, cid)
            mentioned = sum(_decay(d, today) for d in named.values() if since <= d <= today)
            score = exchange + MENTION_WEIGHT * mentioned
            if score > 0:
                ranked.append((score, cid, len(recent), sum(since <= d <= today for d in named.values())))
        ranked.sort(key=lambda r: (-r[0], r[1]))
        self.people = [{"id": cid, "name": shown(model.name[cid]), "score": round(score, 2), "days": days, "mentions": n,
                        "last": last_contact(conn, self.talk[cid])} for score, cid, days, n in ranked[:LIMIT]]

    def page(self, conn: sqlite3.Connection, model, cid: str) -> dict:
        c = self.talk.get(cid) or Contact()
        named = self.mentions.of(conn, cid)
        newest = sorted(named, key=lambda e: (named[e], e), reverse=True)
        records = []
        for eid in newest[:RECORDS]:
            title, payload = conn.execute("SELECT title, payload FROM event WHERE id = ?", (eid,)).fetchone()
            records.append({**link(conn, eid), "title": title, "topic": json.loads(payload or "{}").get("topic")})
        return {"id": cid, "name": shown(model.name[cid]), "last": last_contact(conn, c),
                "records": records, "records_total": len(named)}


class Pages:
    """The People tab's answers. The list is worked out once per database, set of decisions and day."""

    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._made: tuple | None = None  # (model, day, Directory)

    def _read(self, today: str, answer):
        for _ in range(3):
            model = self.store.model()
            with closing(self.store.checked_conn()) as conn, self._lock:
                if self._made is None or self._made[0] is not model or self._made[1] != today:
                    self._made = (model, today, Directory(conn, model, today))
                out = answer(conn, model, self._made[2])
            if self.store.model() is model:  # else the database was refreshed in between: its row numbers may differ
                break
        return out

    def list(self, today: str | None = None) -> dict:
        today = today or _today()
        return self._read(today, lambda conn, model, d: {"today": today, "people": d.people})

    def person(self, uid: str, today: str | None = None) -> dict | None:
        """`uid` may be an ID from before a merge; the answer carries the current one."""
        today = today or _today()

        def answer(conn, model, d):
            cid = model.resolve(uid)
            return None if cid is None else {"today": today, **d.page(conn, model, cid)}
        return self._read(today, answer)


def _today() -> str:
    return dt.datetime.now(ZoneInfo("Europe/Istanbul")).date().isoformat()
