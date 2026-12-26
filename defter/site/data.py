"""Site veri katmanı: cfv.sqlite SALT-OKUR + kararlar → zaman çizgisi / ağ / kişi yanıtları.

Model (kişi grupları, günlük sayımlar) DB değişene ya da karar yazılana kadar bellekte tutulur.
Pencere sorguları bu günlük sayımlardan hesaplanır; WhatsApp yüz binlerce mesaj olsa da her
kaydırmada tabloyu taramayız.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from defter.timeline import db
from defter.site import calendar_signals, match
from defter.site.decisions import Decisions, ordered
from defter.site import evidence, identity

PHOTO_KINDS = ("photo", "video")
# Defter'in kayıtları (brain_* + commit): kürate notlar "note", sohbet arşivi "convo", git commit'leri "code" şeridine düşer.
DENSITY_KINDS = {"photo": "photo", "video": "photo", "whatsapp": "whatsapp", "calendar": "calendar",
                 "note": "note", "email": "email", "commit": "code", "brain_note": "note",
                 "brain_conversation": "convo", "brain_session": "convo", "workout": "workout", "play": "music",
                 "linkedin": "whatsapp", "instagram": "whatsapp"}
EVENT_BODY_LIMIT = 12000  # panelde gösterilen en çok karakter; sohbetler yüzlerce KB olabilir
# kişinin o dönemdeki ağırlığı: bir ortak etkinlik ≈ 15 mesaj
WEIGHT = {"whatsapp": 1, "email": 2, "photo": 4, "video": 4, "note": 3, "calendar": 15}
MAX = {"person": 45, "calendar": 45, "photos": 45, "note": 20, "chat": 12, "convo": 20}
BOT_EMAIL_RE = re.compile(
    r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|noreply|notifications?|alerts?|mailer-daemon|postmaster|"
    r"bounces?|newsletter|news|marketing|promo|updates?|billing|invoices?|receipts?|support|help|info|"
    r"hello|team|admin|security|accounts?|services?|feedback|welcome|digest|auto|system|robot|bot)[+._@-]",
    re.I,
)
MEAL_TITLE_RE = re.compile(r"\bmeal\s*\d+\b|\böğün\s*\d+\b", re.I)
PR_NOISE_RE = re.compile(r"\bPR[’']?s?\s*#\d+|\b#\d{2,}\b|\bsquash merged\b|\bCI watcher\b|\bCI queue\b", re.I)


def _is_bot_email(addr: str) -> bool:
    s = (addr or "").strip().lower()
    if "@" not in s:
        return False
    return bool(BOT_EMAIL_RE.match(s))


def _topic_category(topic: str | None) -> str:
    t = (topic or "").lower()
    if any(k in t for k in ("hackathon", "talp", "acuhit")):
        return "win"
    if any(k in t for k in ("bilun", "ilay", "bist", "career", "work")):
        return "work"
    if any(k in t for k in ("health", "fitness")):
        return "health"
    if any(k in t for k in ("defter", "second-brain", "infra", "tooling")):
        return "infra"
    return "personal"


def _read_self_identities(life_dir: Path | None) -> tuple[set[str], set[str]]:
    """Read optional me.txt entries so the owner's own person node does not clutter the timeline."""
    if life_dir is None:
        return set(), set()
    me = life_dir / "me.txt"
    if not me.is_file():
        return set(), set()
    raw: set[str] = set()
    norms: set[str] = set()
    for ln in me.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        raw.add(s.lower())
        n = match.norm_name(s)
        if n:
            norms.add(n)
    return raw, norms


def open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _db_sig(path: Path) -> tuple:
    out = []
    for p in (path, path.with_name(path.name + "-wal")):
        try:
            st = p.stat()
            out.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            out.append(None)
    return tuple(out)


def _day_add(d: str, n: int) -> str:
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


def bucket_of(d: str, step: str) -> str:
    if step == "month":
        return d[:7] + "-01"
    if step == "week":
        x = dt.date.fromisoformat(d)
        return (x - dt.timedelta(days=x.weekday())).isoformat()
    return d


def _bucket_end(b: str, step: str) -> str:
    if step == "month":
        x = dt.date.fromisoformat(b)
        nxt = dt.date(x.year + (x.month == 12), x.month % 12 + 1, 1)
        return (nxt - dt.timedelta(days=1)).isoformat()
    return _day_add(b, 6 if step == "week" else 0)


def _near(a: str, b: str, days: int = 21) -> bool:
    return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days) <= days


def step_for(span_days: int) -> str:
    return "month" if span_days > 900 else "week" if span_days > 120 else "day"


class Model:
    """Bir DB anlık görüntüsü + karar sürümü için hesaplanmış her şey."""

    def __init__(self, conn: sqlite3.Connection, decisions: Decisions, life_dir: Path | None = None,
                 people: identity.Identity | None = None):
        people = people or identity.Identity()
        self.aliases = match.load_aliases(conn)
        self.candidates = match.read_candidates(conn, self.aliases)
        self.moved = match.moved_aliases(conn)
        homes = people.homes()
        self._home = homes
        self._at_home: dict[str, match.Key] = {homes[k]: k for k in sorted(self.aliases, reverse=True) if k in homes}
        # kararlar id sırasıyla gelir: taşınan ad aynı çifte düşerse son karar geçerli
        self.effective = {p: d for p, d in ((self.pair_now(p), d) for p, d in decisions.effective().items()) if p[0] != p[1]}
        r = match.build(self.aliases, self.candidates, self.effective)
        self.group_of, self.edges, self.status = r["group_of"], r["edges"], r["status"]
        # kanonik kişi kimliği (cid) = kalıcı 'k…' kimliği: DB baştan kurulsa da aynı insanı gösterir (site.identity)
        self.canon_of_person: dict[int, str] = {}
        self.members: dict[str, list[match.Key]] = {}
        self.name: dict[str, str] = {}
        root_canon: dict[match.Key, str] = {}
        ids, self.merged = people.assign(list(r["groups"].values()), self.moved)
        for (root, keys), cid in zip(r["groups"].items(), ids):
            root_canon[root] = cid
            self.members[cid] = sorted(keys)
            self.name[cid] = match.group_name(keys, self.aliases)
            for k in keys:
                self.canon_of_person[self.aliases[k].person_id] = cid
        self.canon_of_key = {k: root_canon[root] for k, root in self.group_of.items()}
        self.root_of_canon = {c: root for root, c in root_canon.items()}

        self.synthetic = bool(conn.execute(
            "SELECT 1 FROM meta WHERE key = 'synthetic' AND value = '1'").fetchone())
        self.self_cids: set[str] = set()
        if not self.synthetic:
            self_raw, self_norms = _read_self_identities(life_dir)
            if self_raw or self_norms:
                for cid, keys in self.members.items():
                    for k in keys:
                        al = self.aliases[k]
                        if (k[1].lower() in self_raw
                                or (al.name and al.name.lower() in self_raw)
                                or (al.norm and al.norm in self_norms)):
                            self.self_cids.add(cid)
                            break

        # Gerçek insanlar: WhatsApp/Rehber/Foto/Takvim kişileri VEYA kullanıcının en az 1 giden mail attığı
        # (ve otomatik/noreply olmayan) e-posta adresleri. Tek yönlü bülten/banka/SaaS botları elenir.
        out_email_pids = {
            r[0] for r in conn.execute(
                "SELECT DISTINCT ep.person_id FROM event_person ep JOIN event e ON e.id = ep.event_id "
                "WHERE e.kind = 'email' AND json_extract(e.payload, '$.direction') = 'out'"
            )
        }
        cal_pids = {
            r[0] for r in conn.execute(
                "SELECT DISTINCT ep.person_id FROM event_person ep JOIN event e ON e.id = ep.event_id "
                "WHERE e.kind = 'calendar'"
            )
        }
        self.human_cids: set[str] = set()
        for cid, keys in self.members.items():
            if cid in self.self_cids:
                continue
            if self.synthetic:
                self.human_cids.add(cid)
                continue
            has_non_email = any(k[0] not in ("email", "gmail") for k in keys)
            pids = {self.aliases[k].person_id for k in keys}
            if has_non_email or (pids & cal_pids):
                self.human_cids.add(cid)
                continue
            if pids & out_email_pids:
                non_bot_email = any(k[0] in ("email", "gmail") and not _is_bot_email(k[1]) for k in keys)
                if non_bot_email:
                    self.human_cids.add(cid)

        # kişi × gün × tür sayımı (tek tarama)
        self.pday: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        for pid, day, kind, n in conn.execute(
                "SELECT ep.person_id, e.local_date, e.kind, count(DISTINCT e.id) FROM event_person ep "
                "JOIN event e ON e.id = ep.event_id WHERE e.kind != 'dream' GROUP BY 1, 2, 3 ORDER BY 2"):
            cid = self.canon_of_person.get(pid)
            if cid is not None:
                self.pday[cid].append((day, kind, n))
        self.pday_days = {c: [r[0] for r in rows] for c, rows in self.pday.items()}

        # Free and read-only calendar entries stay visible but do not count as the owner's busy time.
        calendar_rows = [(r["id"], r["title"], r["local_date"], r["time_quality"] == "day",
                          calendar_signals.payload_of(r["payload"])) for r in conn.execute(
            "SELECT id, title, local_date, time_quality, payload FROM event WHERE kind = 'calendar'")]
        idle = {eid: day for eid, _, day, _, payload in calendar_rows
                if calendar_signals.availability(payload) != "busy"}
        idle_days: dict[str, int] = defaultdict(int)
        for day in idle.values():
            idle_days[day] += 1
        self.idle_pday: dict[tuple[int, str], int] = defaultdict(int)
        if idle:
            for eid, pid in conn.execute("SELECT DISTINCT ep.event_id, ep.person_id FROM event_person ep "
                                         "JOIN event e ON e.id = ep.event_id WHERE e.kind = 'calendar'"):
                if eid in idle and pid in self.canon_of_person:
                    self.idle_pday[self.canon_of_person[pid], idle[eid]] += 1
        self.semesters = calendar_signals.semesters(row[1:] for row in calendar_rows)

        # gün × tür yoğunluğu
        self.days: list[str] = []
        self.dens: list[dict[str, int]] = []
        self.lane_totals: dict[str, int] = defaultdict(int)
        self.lane_first: dict[str, str] = {}  # first day each lane has any record: earlier days are not covered
        cur = None
        for day, kind, n in conn.execute(
                "SELECT local_date, kind, count(*) FROM event GROUP BY 1, 2 ORDER BY 1"):
            k = DENSITY_KINDS.get(kind)
            if not k:
                continue
            if day != cur:
                self.days.append(day)
                self.dens.append(defaultdict(int))
                cur = day
            self.dens[-1][k] += n - (idle_days.get(day, 0) if kind == "calendar" else 0)
            self.lane_totals[k] += n
            self.lane_first.setdefault(k, day)

        # grup sohbetleri: sohbet × gün mesaj sayısı + üyeler
        self.chat_day: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for chat, day, n in conn.execute(
                "SELECT json_extract(payload, '$.chat_jid'), local_date, count(*) FROM event "
                "WHERE kind = 'whatsapp' AND json_extract(payload, '$.chat_type') = 'group' "
                "GROUP BY 1, 2 ORDER BY 2"):
            self.chat_day[chat].append((day, n))
        self.chat_name = {jid: name for jid, name in conn.execute(
            "SELECT json_extract(payload, '$.chat_jid'), max(title) FROM event "
            "WHERE kind = 'whatsapp' AND json_extract(payload, '$.chat_type') = 'group' GROUP BY 1")}
        self.chat_members: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for chat, pid, n in conn.execute(
                "SELECT json_extract(e.payload, '$.chat_jid'), ep.person_id, count(*) FROM event e "
                "JOIN event_person ep ON ep.event_id = e.id WHERE e.kind = 'whatsapp' "
                "AND ep.role = 'sender' GROUP BY 1, 2"):
            cid = self.canon_of_person.get(pid)
            if cid is not None:
                self.chat_members[chat][cid] += n
        evidence.apply(self, conn)

    # -- yardımcılar
    def key_now(self, k: match.Key) -> match.Key:
        """Karar yazıldığındaki takma ad → bugünkü (kimliği sonradan belli olan WhatsApp adı taşınmış olabilir)."""
        if k in self.aliases:
            return k
        # kayıtta iz yoksa kalıcı kimlik: adın kimliğini bugün taşıyan takma ad
        return self.moved.get(k) or self._at_home.get(self._home.get(k, ""), k)

    def pair_now(self, pair: tuple[match.Key, match.Key]) -> tuple[match.Key, match.Key]:
        return ordered(self.key_now(pair[0]), self.key_now(pair[1]))

    def resolve(self, uid: str) -> str | None:
        """Bir bağlantıdaki kimlik → bugünkü kişi (birleşmişse yenisi); kişi veride yoksa None."""
        cid = identity.follow(str(uid), self.merged)
        return cid if cid in self.members else None

    def person_ids(self, cid: str) -> list[int]:
        return sorted({self.aliases[k].person_id for k in self.members.get(cid, [])})

    def person_rows(self, cid: str, d0: str, d1: str):
        days = self.pday_days.get(cid, [])
        rows = self.pday.get(cid, [])
        return rows[bisect_left(days, d0):bisect_right(days, d1)]


class NotSynthetic(RuntimeError):
    """CFV_SITE_REQUIRE_SYNTHETIC=1 iken DB'de meta.synthetic=1 yok: gerçek veri sunulmaz."""


class Store:
    def __init__(self, db_path: Path | None = None, decisions: Decisions | None = None,
                 require_synthetic: bool | None = None, life_dir: Path | None = None):
        if require_synthetic is None:
            require_synthetic = os.environ.get("CFV_SITE_REQUIRE_SYNTHETIC") == "1"
        self.require_synthetic = require_synthetic
        self.db_path = db_path or db.default_db_path()
        self.life_dir = life_dir if life_dir is not None else (None if require_synthetic else db.data_dir() / "life")
        self.decisions = decisions or Decisions()
        self.people = identity.Identity(self.decisions.path.with_name("people.sqlite"))
        self._lock = threading.Lock()
        self._model: Model | None = None
        self._key = None

    def conn(self) -> sqlite3.Connection:
        return open_ro(self.db_path)

    def checked_conn(self) -> sqlite3.Connection:
        conn = self.conn()
        if self.require_synthetic:
            # Validate and read from the same snapshot across a concurrent database refresh.
            try:
                conn.execute("BEGIN")
                if not conn.execute("SELECT 1 FROM meta WHERE key = 'synthetic' AND value = '1'").fetchone():
                    raise NotSynthetic(str(self.db_path))
            except Exception:
                conn.close()
                raise
        return conn

    def model(self) -> Model:
        me_path = (self.life_dir / "me.txt") if self.life_dir else None
        me_sig = None
        if me_path is not None:
            try:
                st = me_path.stat()
                me_sig = (st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                me_sig = None
        key = (_db_sig(self.db_path), self.decisions.signature(), me_sig)
        with self._lock:
            if self._model is None or key != self._key:
                with closing(self.conn()) as c:
                    if self.require_synthetic and not c.execute(
                            "SELECT 1 FROM meta WHERE key = 'synthetic' AND value = '1'").fetchone():
                        self._model = None
                        raise NotSynthetic(str(self.db_path))
                    self._model = Model(c, self.decisions, life_dir=self.life_dir, people=self.people)
                self._key = key
            return self._model

    # ---------------------------------------------------------------- uçlar
    def meta(self) -> dict:
        m = self.model()
        pending = sum(1 for x in self.grouped_candidates(m) if x["status"] == "pending")
        return {"first": m.days[0] if m.days else None, "last": m.days[-1] if m.days else None,
                "synthetic": m.synthetic, "people": len(m.members), "pending_matches": pending,
                "lanes": dict(m.lane_totals), "lane_first": dict(m.lane_first)}

    def person_strip(self, uid: str, d0: str, d1: str, step: str | None = None) -> dict | None:
        """Timeline strip for a single pinned person over [d0, d1]."""
        m = self.model()
        cid = m.resolve(uid)
        if cid is None:
            return None
        span = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
        step = step or ("day" if span <= 400 else "week")
        out: dict[str, dict[str, int]] = {}
        for day, kind, n in m.person_rows(cid, d0, d1):
            b = out.setdefault(bucket_of(day, step), defaultdict(int))
            b["total"] += n
            dk = DENSITY_KINDS.get(kind, kind)
            b[dk] += n
        return {"id": cid, "name": m.name[cid], "step": step,
                "buckets": [{"d": d, **v} for d, v in sorted(out.items())]}

    def hours(self, d0: str, d1: str) -> dict:
        """Minute/hour blocks for zoomed-in timelines (<= 5 days)."""
        span = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
        if span > 5:
            raise ValueError("hours range too wide")
        slot_ms = 15 * 60 * 1000
        grouped: dict[tuple[str, int], dict] = {}
        blocks: list[dict] = []
        with closing(self.conn()) as c:
            rows = c.execute(
                """SELECT id, kind, title, start_utc, end_utc, local_date, time_quality, payload
                   FROM event
                   WHERE kind != 'dream' AND local_date BETWEEN ? AND ?
                   ORDER BY start_utc ASC, id ASC LIMIT 6000""",
                (d0, d1),
            ).fetchall()
        for r in rows:
            lane = DENSITY_KINDS.get(r["kind"])
            if not lane or not r["start_utc"]:
                continue
            try:
                st = dt.datetime.fromisoformat(r["start_utc"].replace("Z", "+00:00"))
            except ValueError:
                continue
            if st.tzinfo is None:
                st = st.replace(tzinfo=dt.timezone.utc)
            t0 = int(st.timestamp() * 1000)
            if lane in ("calendar", "note", "convo", "workout"):
                t1 = t0 + slot_ms
                if r["end_utc"]:
                    try:
                        en = dt.datetime.fromisoformat(r["end_utc"].replace("Z", "+00:00"))
                        if en.tzinfo is None:
                            en = en.replace(tzinfo=dt.timezone.utc)
                        t1 = max(t0 + slot_ms, int(en.timestamp() * 1000))
                    except ValueError:
                        pass
                block = {
                    "lane": lane, "t0": t0, "t1": t1, "at": t0, "n": 1, "day": r["local_date"],
                    "label": (r["title"] or "")[:80], "eid": r["id"], "kind": r["kind"],
                    "allday": r["time_quality"] == "day",
                }
                if lane == "calendar":
                    block["avail"] = calendar_signals.availability(calendar_signals.payload_of(r["payload"]))
                blocks.append(block)
                continue
            slot = (t0 // slot_ms) * slot_ms
            key = (lane, slot)
            item = grouped.get(key)
            if item is None:
                item = {
                    "lane": lane, "t0": slot, "t1": slot + slot_ms, "at": t0, "n": 0, "day": r["local_date"],
                    "label": (r["title"] or "")[:80],
                }
                if lane == "code":
                    item["human"] = 0
                    item["agent"] = 0
                grouped[key] = item
            item["n"] += 1
            if lane == "code":
                payload = json.loads(r["payload"] or "{}")
                if payload.get("actor") == "agent":
                    item["agent"] += 1
                else:
                    item["human"] += 1
        blocks.extend(grouped.values())
        blocks.sort(key=lambda b: (b["t0"], b["lane"]))
        return {"from": d0, "to": d1, "blocks": blocks}

    def density(self, d0: str, d1: str, step: str | None = None) -> dict:
        m = self.model()
        span = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days
        step = step or ("day" if span <= 400 else "week")
        out: dict[str, dict[str, int]] = {}
        for i in range(bisect_left(m.days, d0), bisect_right(m.days, d1)):
            b = out.setdefault(bucket_of(m.days[i], step), defaultdict(int))
            for k, n in m.dens[i].items():
                b[k] += n
        return {"step": step, "buckets": [{"d": d, **v} for d, v in sorted(out.items())]}

    def window(self, d0: str, d1: str) -> dict:
        """Görünen aralığın düğümleri ve bağları. Çok uzun aralıkta toplanmış (aylık/haftalık)."""
        m = self.model()
        span = max(1, (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days)
        step = step_for(span)
        nodes, links = [], []

        # -- kişiler (yalnız gerçek insanlar: WhatsApp/Rehber/Foto/Takvim + 2 yönlü e-posta)
        scored = []
        for cid in m.pday:
            if cid in m.self_cids or cid not in m.human_cids:
                continue
            rows = m.person_rows(cid, d0, d1)
            if not rows:
                continue
            w = tw = 0.0
            counts = defaultdict(int)
            for day, kind, n in rows:
                x = WEIGHT.get(kind, 1) * (n - m.idle_pday.get((cid, day), 0) if kind == "calendar" else n)
                w += x
                tw += x * dt.date.fromisoformat(day).toordinal()
                counts[kind] += n
            if not w:  # only free or read-only calendar entries in this range
                continue
            scored.append((w, cid, tw / w, counts, rows[0][0], rows[-1][0]))
        scored.sort(reverse=True)
        shown = {}
        for w, cid, tmean, counts, first, last in scored[:MAX["person"]]:
            shown[cid] = True
            raw_label = m.name[cid]
            label = raw_label.split("@", 1)[0] if ("@" in raw_label and " " not in raw_label) else raw_label
            nodes.append({"id": f"p:{cid}", "type": "person", "label": label, "w": round(w, 1),
                          "t": dt.date.fromordinal(round(tmean)).isoformat(), "t0": first, "t1": last,
                          "counts": dict(counts)})

        with closing(self.conn()) as c:
            eras = self._eras(c, m, d0, d1)
            milestones = self._milestones(c, d0, d1, span)
            # -- takvim olayları (önem: süre + foto + katılımcı)
            cal = c.execute("""
                SELECT e.id, e.title, e.start_utc, e.end_utc, e.local_date, e.time_quality, e.payload,
                       (SELECT count(*) FROM event_link l WHERE l.b = e.id AND l.kind = 'photo_at') photos,
                       (SELECT group_concat(person_id) FROM event_person WHERE event_id = e.id) people
                FROM event e WHERE e.kind = 'calendar' AND e.local_date BETWEEN ? AND ?""", (d0, d1)).fetchall()
            avail = {r["id"]: calendar_signals.availability(calendar_signals.payload_of(r["payload"])) for r in cal}
            def cal_score(r):
                if avail[r["id"]] == "readonly":
                    return 0.1  # someone else's calendar: nothing in it is evidence about the owner
                if avail[r["id"]] == "free":
                    return 0.5 + r["photos"] / 4  # length and guests do not count, photos taken then still do
                days = 0
                if r["end_utc"]:
                    days = (dt.datetime.fromisoformat(r["end_utc"].replace("Z", "+00:00")) -
                            dt.datetime.fromisoformat(r["start_utc"].replace("Z", "+00:00"))).total_seconds() / 86400
                ppl = len(r["people"].split(",")) if r["people"] else 0
                return (1 + r["photos"] / 4 + ppl * 2 + (8 * days if days >= 1 else 0))
            cal = sorted(cal, key=cal_score, reverse=True)[:MAX["calendar"]]
            cal_ids = []
            for r in cal:
                cal_ids.append(r["id"])
                nodes.append({"id": f"c:{r['id']}", "type": "calendar", "label": r["title"] or "(adsız)",
                              "t": r["local_date"], "w": round(cal_score(r), 1), "photos": r["photos"],
                              "start": r["start_utc"], "end": r["end_utc"], "allday": r["time_quality"] == "day",
                              "avail": avail[r["id"]]})
                for pid in {m.canon_of_person.get(int(p)) for p in (r["people"] or "").split(",") if p}:
                    if pid in shown:
                        links.append({"s": f"p:{pid}", "t": f"c:{r['id']}", "k": "attendee"})

            # -- foto kümeleri: kova (gün/hafta/ay) başına bir düğüm
            pb: dict[str, dict] = {}
            for r in c.execute(
                    "SELECT e.local_date d, count(*) n, min(m.id) mid FROM event e JOIN media m ON m.event_id = e.id "
                    "WHERE e.kind IN ('photo','video') AND e.local_date BETWEEN ? AND ? GROUP BY 1", (d0, d1)):
                b = bucket_of(r["d"], step)
                x = pb.setdefault(b, {"n": 0, "mid": r["mid"], "days": []})
                x["n"] += r["n"]
                x["days"].append(r["d"])
            top = sorted(pb.items(), key=lambda kv: -kv[1]["n"])[:MAX["photos"]]
            for b, x in top:
                end = _bucket_end(b, step)
                nid = f"f:{b}:{step}"
                nodes.append({"id": nid, "type": "photos", "label": f"{x['n']} foto", "t": b, "w": x["n"],
                              "n": x["n"], "media": x["mid"], "from": b, "to": end,
                              "tmid": x["days"][len(x["days"]) // 2]})
                # kişi ↔ foto kümesi: o günlerde fotoda görünen gösterilen kişiler
                dset = set(x["days"])
                for cid in shown:
                    n = sum(k for day, kind, k in m.person_rows(cid, min(dset), max(dset))
                            if kind in PHOTO_KINDS and day in dset)
                    if n:
                        links.append({"s": f"p:{cid}", "t": nid, "k": "in_photo", "n": n})
                # foto kümesi ↔ takvim (photo_at)
            if cal_ids and top:
                bucket_node = {b: f"f:{b}:{step}" for b, _ in top}
                q = ",".join("?" * len(cal_ids))
                for b_id, d in c.execute(
                        f"SELECT DISTINCT l.b, p.local_date FROM event_link l JOIN event p ON p.id = l.a "
                        f"WHERE l.kind = 'photo_at' AND l.b IN ({q})", cal_ids):
                    nid = bucket_node.get(bucket_of(d, step))
                    if nid:
                        links.append({"s": f"c:{b_id}", "t": nid, "k": "photo_at"})

            # -- notlar
            for r in c.execute(
                    "SELECT e.id, e.title, e.local_date, length(e.body) L, "
                    "(SELECT group_concat(person_id) FROM event_person WHERE event_id = e.id) people "
                    "FROM event e WHERE e.kind IN ('note','brain_note') AND e.local_date BETWEEN ? AND ? "
                    "ORDER BY L DESC LIMIT ?", (d0, d1, MAX["note"])):
                nodes.append({"id": f"n:{r['id']}", "type": "note", "label": r["title"] or "(not)",
                              "t": r["local_date"], "w": r["L"] or 1})
                for pid in {m.canon_of_person.get(int(p)) for p in (r["people"] or "").split(",") if p}:
                    if pid in shown:
                        links.append({"s": f"p:{pid}", "t": f"n:{r['id']}", "k": "mentioned"})

            # -- Defter sohbet arşivi (Claude Code, Codex, Antigravity, eski dışa aktarımlar): en uzunlar
            for r in c.execute(
                    "SELECT e.id, e.title, e.local_date, length(e.body) L FROM event e "
                    "WHERE e.kind IN ('brain_conversation','brain_session') AND e.local_date BETWEEN ? AND ? "
                    "ORDER BY L DESC LIMIT ?", (d0, d1, MAX["convo"])):
                nodes.append({"id": f"s:{r['id']}", "type": "convo", "label": r["title"] or "(sohbet)",
                              "t": r["local_date"], "w": r["L"] or 1})

        # -- grup sohbetleri
        chats = []
        for jid, rows in m.chat_day.items():
            days = [d for d, _ in rows]
            sel = rows[bisect_left(days, d0):bisect_right(days, d1)]
            n = sum(k for _, k in sel)
            if n:
                tmean = sum(dt.date.fromisoformat(d).toordinal() * k for d, k in sel) / n
                chats.append((n, jid, tmean))
        for n, jid, tmean in sorted(chats, reverse=True)[:MAX["chat"]]:
            nid = "g:" + hashlib.sha1(jid.encode()).hexdigest()[:12]
            nodes.append({"id": nid, "type": "chat", "label": m.chat_name.get(jid) or "grup", "w": n,
                          "t": dt.date.fromordinal(round(tmean)).isoformat(), "n": n})
            for cid, k in m.chat_members[jid].items():
                if cid in shown:
                    links.append({"s": f"p:{cid}", "t": nid, "k": "member", "n": k})

        return {"from": d0, "to": d1, "step": step, "nodes": nodes, "links": links,
                "eras": eras, "milestones": milestones}

    def _eras(self, c: sqlite3.Connection, m: Model, d0: str, d1: str) -> list[dict]:
        """Zone 1 horizontal chapters: curated vault eras + auto-derived major repo spans."""
        today = m.days[-1] if m.days else dt.date.today().isoformat()
        eras: list[dict] = []
        covered_slugs: set[str] = set()
        for r in c.execute(
                "SELECT id, title, body, local_date, payload FROM event WHERE kind = 'era' ORDER BY local_date ASC"):
            payload = json.loads(r["payload"] or "{}")
            start = r["local_date"]
            end = payload.get("end_date") or today
            ongoing = not bool(payload.get("end_date"))
            slug = re.sub(r"[^a-z0-9]+", "", (payload.get("era_id") or r["title"] or "").lower())
            if slug:
                covered_slugs.add(slug)
            title_slug = re.sub(r"[^a-z0-9]+", "", (r["title"] or "").lower())
            if title_slug:
                covered_slugs.add(title_slug)
            if end < d0 or start > d1:
                continue
            eras.append({
                "id": f"era:{r['id']}", "eid": r["id"], "title": r["title"],
                "start": start, "end": end, "ongoing": ongoing,
                "category": payload.get("category") or "work", "source": "curated",
                "summary": r["body"] or "", "note_ref": payload.get("note_ref"),
            })

        # Auto-derive major repo eras (≥20 commits) if not already covered by a curated era
        for r in c.execute(
                """SELECT json_extract(payload, '$.repo') AS repo, COUNT(*) AS n,
                          MIN(local_date) AS first_day, MAX(local_date) AS last_day
                   FROM event WHERE kind = 'commit'
                   GROUP BY repo HAVING n >= 20 ORDER BY first_day ASC"""):
            repo = str(r["repo"] or "")
            short = repo.split("/")[-1]
            slug = re.sub(r"[^a-z0-9]+", "", short.lower())
            if not slug or any(slug in cs or cs in slug for cs in covered_slugs):
                continue
            start, end = r["first_day"], r["last_day"]
            if end < d0 or start > d1:
                continue
            eras.append({
                "id": f"repo:{short}", "eid": None, "title": short,
                "start": start, "end": end, "ongoing": False,
                "category": _topic_category(short), "source": "repo",
                "commits": int(r["n"]), "summary": f"{repo} ({r['n']} commit)", "note_ref": None,
            })
        eras.sort(key=lambda e: (e["start"], e["end"]))
        # Suggested semesters go last, so a curated or repo era never loses its row to a guess.
        now = dt.date.today().isoformat()
        curated = [(e["start"], e["end"]) for e in eras if e["source"] == "curated"]
        for s in m.semesters:
            if s["end"] < d0 or s["start"] > d1 or any(_near(s["start"], a) and _near(s["end"], b) for a, b in curated):
                continue
            eras.append({
                "id": f"cal:{s['start']}:{s['titles'][0]}", "eid": None, "title": s["titles"][0],
                "start": s["start"], "end": s["end"], "ongoing": s["start"] <= now <= s["end"],
                "category": "personal", "source": "calendar", "suggested": True,
                "term": s["term"], "year": s["year"], "titles": s["titles"], "meetings": s["meetings"],
                "summary": "", "note_ref": None,
            })
        return eras

    def _milestones(self, c: sqlite3.Connection, d0: str, d1: str, span_days: int) -> list[dict]:
        """Zone 2 zoom-aware life events: Tier 1 milestones always; Tier 2 decisions/events ≤90d; Tier 3 ≤14d."""
        out: list[dict] = []
        seen_keys: set[tuple[str, str]] = set()

        # Tier 1: curated milestones + notes marked milestone=true
        for r in c.execute(
                """SELECT id, kind, title, body, local_date, payload FROM event
                   WHERE (kind = 'milestone' OR (kind = 'brain_note' AND json_extract(payload, '$.milestone') = 1))
                     AND local_date BETWEEN ? AND ?
                   ORDER BY local_date ASC, id ASC""",
                (d0, d1)):
            payload = json.loads(r["payload"] or "{}")
            title = (r["title"] or "").strip()
            if not title:
                continue
            seen_keys.add((r["local_date"], title.lower()[:32]))
            out.append({
                "id": f"ms:{r['id']}", "eid": r["id"], "t": r["local_date"],
                "title": title, "category": payload.get("category") or _topic_category(payload.get("topic")),
                "tier": 1, "kind": "milestone" if r["kind"] == "milestone" else "note",
                "summary": (r["body"] or "")[:240], "note_ref": payload.get("note_ref") or payload.get("brain_ref"),
            })

        # Fallback if vault has no curated milestones: repo launch dates (≥20 commits)
        if not out:
            for r in c.execute(
                    """SELECT json_extract(payload, '$.repo') AS repo, COUNT(*) AS n, MIN(local_date) AS first_day
                       FROM event WHERE kind = 'commit' GROUP BY repo HAVING n >= 20 ORDER BY first_day ASC"""):
                day = r["first_day"]
                if d0 <= day <= d1:
                    short = str(r["repo"] or "git").split("/")[-1]
                    out.append({
                        "id": f"ms-repo:{short}", "eid": None, "t": day,
                        "title": f"{short} başlangıç", "category": _topic_category(short),
                        "tier": 1, "kind": "repo", "summary": f"{r['repo']} ({r['n']} commit)", "note_ref": None,
                    })

        # Tier 2 (≤90 days) & Tier 3 (≤14 days): decisions & non-micro events from brain_note logs
        if span_days <= 90:
            rows = c.execute(
                """SELECT id, title, body, local_date, payload FROM event
                   WHERE kind = 'brain_note'
                     AND json_extract(payload, '$.note_kind') IN ('decision', 'event')
                     AND local_date BETWEEN ? AND ?
                   ORDER BY local_date ASC, id ASC""",
                (d0, d1),
            ).fetchall()
            ranked: list[tuple[int, str, sqlite3.Row, dict]] = []
            for r in rows:
                payload = json.loads(r["payload"] or "{}")
                title = (r["title"] or "").strip()
                topic = (payload.get("topic") or "").lower()
                if not title or MEAL_TITLE_RE.search(title):
                    continue
                if span_days > 14 and topic == "fitness":
                    continue
                if span_days > 21 and PR_NOISE_RE.search(title):
                    continue
                if (r["local_date"], title.lower()[:32]) in seen_keys:
                    continue
                src = (payload.get("note_source") or "").lower()
                nkind = payload.get("note_kind") or "event"
                score = 0
                if src == "manual":
                    score += 30
                elif src in ("codex", "claude-code", "opencode"):
                    score += 15
                if nkind == "decision":
                    score += 10
                if topic in ("safa", "bilun", "defter", "talp-hackathon", "meta-hackathon"):
                    score += 6
                ranked.append((score, r["local_date"], r, payload))

            ranked.sort(key=lambda x: (-x[0], x[1]))
            per_day_cap = 2 if span_days <= 14 else 1
            total_cap = 28 if span_days <= 14 else 18
            per_day: dict[str, int] = defaultdict(int)
            added = 0
            for _, day, r, payload in ranked:
                if added >= total_cap or per_day[day] >= per_day_cap:
                    continue
                per_day[day] += 1
                added += 1
                out.append({
                    "id": f"ms:{r['id']}", "eid": r["id"], "t": day,
                    "title": r["title"].strip(),
                    "category": _topic_category(payload.get("topic")),
                    "tier": 3 if span_days <= 14 else 2,
                    "kind": payload.get("note_kind") or "event",
                    "topic": payload.get("topic"),
                    "summary": (r["body"] or "")[:240],
                    "note_ref": payload.get("brain_ref"),
                })

        out.sort(key=lambda x: (x["t"], x["tier"], x["id"]))
        return out

    # ---------------------------------------------------------------- kişi
    def alias_view(self, m: Model, k: match.Key) -> dict:
        al = m.aliases[k]
        shown = k[1]
        if k[0] == "whatsapp" and k[1].endswith("@lid"):
            shown = f"…{k[1].split('@', 1)[0][-4:]}"
        elif k[0] in ("whatsapp", "phone") or (k[0] == "contacts" and k[1].startswith("+")):
            d = match.phone_digits(k[1])
            shown = f"…{d[-4:]}" if d else k[1]
        elif k[0] == "contacts":
            shown = "rehber kartı"
        elif k[0] == "iphone-photos":
            shown = "yüz etiketi"
        return {"kind": k[0], "alias": k[1], "name": al.name, "shown": shown}

    def person(self, uid: str) -> dict | None:
        m = self.model()
        cid = m.resolve(uid)
        if cid is None:
            return None
        weeks: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        totals = defaultdict(int)
        for day, kind, n in m.pday.get(cid, []):
            weeks[bucket_of(day, "week")][DENSITY_KINDS.get(kind, kind)] += n
            totals[kind] += n
        pids = m.person_ids(cid)
        q = ",".join("?" * len(pids))
        with closing(self.conn()) as c:
            photos = [dict(r) for r in c.execute(
                f"SELECT DISTINCT m.id, e.local_date d, e.kind FROM event_person ep JOIN event e ON e.id = ep.event_id "
                f"JOIN media m ON m.event_id = e.id WHERE ep.person_id IN ({q}) AND e.kind IN ('photo','video') "
                f"AND m.role = 'original' ORDER BY e.start_utc DESC LIMIT 240", pids)]
            events = [dict(r) for r in c.execute(
                f"SELECT DISTINCT e.id, e.title, e.local_date d, e.kind, ep.role FROM event_person ep "
                f"JOIN event e ON e.id = ep.event_id WHERE ep.person_id IN ({q}) "
                f"AND e.kind IN ('calendar','note') ORDER BY e.start_utc DESC LIMIT 200", pids)]
        root = m.root_of_canon[cid]
        edges = [{"a": self.alias_view(m, e.a), "b": self.alias_view(m, e.b), "via": e.via,
                  "method": e.method, "method_label": match.METHOD_LABEL.get(e.method, "elle"),
                  "confidence": e.confidence, "decision_id": e.decision_id}
                 for e in m.edges.get(root, [])]
        mine = set(m.members[cid])
        cands = [self.candidate_view(m, x) for x in self.grouped_candidates(m)
                 if x["status"] == "pending" and (x["cand"].a in mine or x["cand"].b in mine)]
        groups = sorted(((n, m.chat_name.get(j, "grup")) for j, mem in m.chat_members.items()
                         for c2, n in mem.items() if c2 == cid), reverse=True)
        return {"id": cid, "name": m.name[cid], "aliases": [self.alias_view(m, k) for k in m.members[cid]],
                "totals": dict(totals), "weeks": [{"d": d, **v} for d, v in sorted(weeks.items())],
                "photos": photos, "events": events, "edges": edges, "candidates": cands,
                "groups": [{"name": g, "n": n} for n, g in groups[:10]]}

    def search_people(self, q: str, limit: int = 12) -> list[dict]:
        m = self.model()
        nq = match.norm_name(q)
        if not nq:
            return []
        hits = []
        for cid, keys in m.members.items():
            names = {m.aliases[k].norm for k in keys}
            if any(nq in n for n in names):
                total = sum(n for _, _, n in m.pday.get(cid, []))
                hits.append((not any(n.startswith(nq) for n in names), -total, cid))
        hits.sort()
        return [{"id": cid, "name": m.name[cid], "total": -t} for _, t, cid in hits[:limit]]

    def photos(self, d0: str, d1: str, limit: int = 300) -> list[dict]:
        with closing(self.conn()) as c:
            return [dict(r) for r in c.execute(
                "SELECT m.id, e.local_date d, e.kind FROM event e JOIN media m ON m.event_id = e.id "
                "WHERE e.kind IN ('photo','video') AND m.role = 'original' AND e.local_date BETWEEN ? AND ? "
                "ORDER BY e.start_utc LIMIT ?", (d0, d1, limit))]

    def calendar_event(self, eid: int) -> dict | None:
        m = self.model()
        with closing(self.conn()) as c:
            r = c.execute("SELECT id, title, body, start_utc, end_utc, local_date, time_quality, kind, payload FROM event "
                          "WHERE id = ? AND kind IN ('calendar','note','brain_note','brain_conversation','brain_session','milestone','era','workout')",
                          (eid,)).fetchone()
            if not r:
                return None
            ppl = {m.canon_of_person.get(p) for p, in c.execute(
                "SELECT person_id FROM event_person WHERE event_id = ?", (eid,))}
            photos = [dict(x) for x in c.execute(
                "SELECT m.id, p.local_date d, p.kind FROM event_link l JOIN event p ON p.id = l.a "
                "JOIN media m ON m.event_id = p.id WHERE l.b = ? AND l.kind = 'photo_at' AND m.role = 'original' "
                "ORDER BY p.start_utc LIMIT 120", (eid,))]
            payload = json.loads(r["payload"] or "{}")
            linked_id = None
            linked_title = None
            note_ref = payload.get("note_ref")
            if note_ref and r["kind"] in ("milestone", "era"):
                lr = None
                try:
                    lr = c.execute(
                        "SELECT e.id, e.title FROM brain_reference br JOIN event e ON e.id = br.event_id WHERE br.ref = ?",
                        (note_ref,),
                    ).fetchone()
                except sqlite3.Error:
                    lr = None
                if not lr and note_ref.startswith("note:"):
                    np = note_ref[len("note:"):]
                    lr = c.execute(
                        "SELECT id, title FROM event WHERE kind = 'brain_note' AND json_extract(payload, '$.note_path') = ? LIMIT 1",
                        (np,),
                    ).fetchone()
                if lr:
                    linked_id, linked_title = int(lr["id"]), lr["title"]
        out = {**dict(r), "people": [{"id": p, "name": m.name[p]} for p in ppl if p in m.name], "photos": photos}
        out.pop("payload", None)
        body = out["body"] or ""
        out["body_chars"] = len(body)
        if len(body) > EVENT_BODY_LIMIT:
            out["body"] = body[:EVENT_BODY_LIMIT]
        # Defter başvurusu (ör. "note:topics/bilun"): ajanlar `read` ile tam metni bu adla açar
        out["ref"] = note_ref or payload.get("brain_ref") or (f"note:{payload['note_path']}" if payload.get("note_path") else None)
        if payload.get("category"):
            out["category"] = payload["category"]
        if payload.get("end_date"):
            out["end_date"] = payload["end_date"]
        if linked_id is not None:
            out["linked_event_id"] = linked_id
            out["linked_title"] = linked_title
        return out

    def media_path(self, mid: int) -> tuple[str, str, str, str | None] | None:
        """İstemci yalnız media.id bilir; yol her zaman DB'den gelir (yol dolaşma yok).
        → (dosya yolu, mime, yerel gün, foto ise asset UUID)"""
        with closing(self.conn()) as c:
            r = c.execute("SELECT m.path, m.mime, e.local_date, e.kind, e.external_id FROM media m "
                          "JOIN event e ON e.id = m.event_id WHERE m.id = ?", (mid,)).fetchone()
        if not r:
            return None
        uuid = r["external_id"] if r["kind"] in PHOTO_KINDS else None
        return r["path"], r["mime"] or "", r["local_date"], uuid

    # ---------------------------------------------------------------- eşleşmeler
    def grouped_candidates(self, m: Model) -> list[dict]:
        """Aynı iki kişi grubu arasındaki öneriler tek kart: en güvenlisi + diğer yöntemler."""
        by: dict[tuple, dict] = {}
        for c in sorted(m.candidates, key=lambda c: -c.confidence):
            st = m.status[(c.a, c.b)]
            ga, gb = m.canon_of_key[c.a], m.canon_of_key[c.b]
            gk = (min(ga, gb), max(ga, gb), st if st != "pending" else "pending") if st in ("pending", "implied") \
                else (c.a, c.b)
            if gk in by:
                by[gk]["also"].append(match.METHOD_LABEL.get(c.method, c.method))
                continue
            by[gk] = {"cand": c, "status": st, "also": []}
        return [v for v in by.values() if v["status"] != "implied"]

    def candidate_view(self, m: Model, x: dict) -> dict:
        c = x["cand"]
        dec = m.effective.get(ordered(c.a, c.b))
        def side(k):
            cid = m.canon_of_key[k]
            rows = m.pday.get(cid, [])
            tot = defaultdict(int)
            for _, kind, n in rows:
                tot[kind] += n
            return {**self.alias_view(m, k), "person": cid, "group": m.name[cid],
                    "group_size": len(m.members[cid]), "totals": dict(tot),
                    "first": rows[0][0] if rows else None, "last": rows[-1][0] if rows else None}
        return {"a": side(c.a), "b": side(c.b), "method": c.method,
                "method_label": match.METHOD_LABEL.get(c.method, c.method), "also": x["also"],
                "confidence": c.confidence, "evidence": c.evidence, "rank": c.rank, "status": x["status"],
                "decision_id": dec["id"] if dec else None,
                "decided_by": (dec.get("actor") or "owner") if dec else None,
                "auto_method": dec.get("method") if dec else None,
                "auto_method_label": match.METHOD_LABEL.get(dec.get("method") or "") if dec else None,
                "auto_confidence": dec.get("confidence") if dec else None}

    def matches(self, status: str = "pending") -> dict:
        m = self.model()
        items = [self.candidate_view(m, x) for x in self.grouped_candidates(m)
                 if status == "all" or x["status"] == status]
        items.sort(key=lambda x: (x["status"] != "pending", -x["rank"]))  # bekleyenler önce, etkisi büyük olan üstte
        hist = []
        for d in reversed(self.decisions.all()):
            a, b = m.key_now((d["a_kind"], d["a_alias"])), m.key_now((d["b_kind"], d["b_alias"]))
            if a in m.aliases and b in m.aliases:
                hist.append({"id": d["id"], "at": d["at"], "verdict": d["verdict"], "undone_at": d["undone_at"],
                             "actor": d.get("actor"), "method": d.get("method"),
                             "method_label": match.METHOD_LABEL.get(d.get("method") or "", None),
                             "confidence": d.get("confidence"), "batch": d.get("batch"),
                             "a": self.alias_view(m, a), "b": self.alias_view(m, b)})
        counts = defaultdict(int)
        for x in self.grouped_candidates(m):
            counts[x["status"]] += 1
        return {"items": items, "history": hist[:200], "counts": dict(counts)}

    def decide(self, a: match.Key, b: match.Key, verdict: str, note: str | None = None) -> int:
        m = self.model()
        if a not in m.aliases or b not in m.aliases:
            raise KeyError("takma ad yok")
        return self.decisions.add(a, b, verdict, note)

    def link_people(self, u1: str, u2: str) -> int:
        """Elle bağlama: iki kişi grubunu 'aynı' yap (her grubun ilk takma adı üzerinden)."""
        m = self.model()
        c1, c2 = m.resolve(u1), m.resolve(u2)
        if c1 is None or c2 is None or c1 == c2:
            raise KeyError("kişi")
        return self.decisions.add(m.members[c1][0], m.members[c2][0], "same", "elle bağlandı")
