"""Kişi eşleşmeleri: öneri üretimi + kararlarla birleştirme.

Ingest her kaynaktaki her takma ad (source_kind, alias) için ayrı bir `person` açar; aynı insan
Fotoğraflar'da "Aslı", WhatsApp'ta "Aslı K.", rehberde "Aslı Kaya" olarak üç ayrı kişidir.
Burada:
  1. öneri üretilir: hangi iki takma ad aynı insan olabilir, neden (method) ve ne kadar emin (0..1);
  2. öneriler + Tuna'nın kararları union-find ile kişi gruplarına (kanonik kişi) dönüşür.

Kural: 'different' kararı o iki takma adı ASLA aynı gruba koymaz (dolaylı yoldan da). Eşiği geçen
otomatik öneriler onaysız birleşir ama sitede "otomatik" diye görünür ve reddedilebilir.

cfv.sqlite'ta `person_match` tablosu varsa (ingest üretiyorsa) öneriler oradan okunur; yoksa burada
hesaplanır. Şema önerisi: /srv/cfv/site/PLAN.md §3.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field

from defter.site import names as name_rules

Key = tuple[str, str]

AUTO_MIN = 0.9  # bu güven ve üstü: onaysız birleşir (Tuna reddedebilir)
NAME_EXACT_UNIQUE = 0.92  # aynı tam ad (en az iki kelime), her iki kaynakta tek kişi: otomatik

# Grup adı seçilirken hangi kaynağın adı önce gelir
NAME_RANK = {"contacts": 0, "iphone-photos": 1, "email": 2, "whatsapp": 3}

METHOD_LABEL = {
    "contacts_phone": "rehber telefonu",
    "contact_card": "rehber kartı",
    "name_exact": "aynı isim",
    "name_prefix": "isim kısaltması",
    "first_name": "aynı ilk isim",
    "name_tag": "aynı isim, etiketsiz",
    "name_partial": "eksik ikinci isim",
    "name_fuzzy": "benzer yazılış",
    "email_name": "e-posta adı",
    "email_phone": "e-postada telefon",
    "whatsapp_email": "WhatsApp'ta e-posta",
    "role_address": "ortak/otomatik adres",
    "surname_conflict": "farklı soyad",
    "other_number": "başka WhatsApp numarası",
    "ai_context": "yapay zekâ (bağlam)",
}

# Kişiye değil kuruma/servise ait gönderici adresleri: adın görünen kısmı tek tek kişileri taşır
# ("Mirza <noreply@github.com>", "Tuna <invitations@linkedin.com>"), adres hiçbirinin değildir.
ROLE_WORDS = frozenset("""
noreply donotreply notification notifications notify alert alerts mailer mailerdaemon postmaster bounce bounces
newsletter newsletters news marketing promo promotions update updates billing invoice invoices receipt receipts
support help info information hello team admin security account accounts service services feedback welcome digest
auto system robot bot invitations invitation invite verify verification contact events careers jobs sales orders
order shop store members community messages reply reminders calendar
bilgi iletisim destek bildirim bildirimler duyuru duyurular kampanya haber haberler musteri hizmetler fatura
""".split())
_UUIDISH = re.compile(r"^[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{8,12}$")


def norm_name(s: str | None) -> str:
    """Karşılaştırma için ad: Türkçe katlama, aksansız, küçük harf, yalnız harf ve boşluk."""
    if not s:
        return ""
    s = s.replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z\s.]", " ", s)
    return " ".join(s.split())


def phone_digits(alias: str) -> str | None:
    """WhatsApp JID ('900001234567@s.whatsapp.net') ya da rehber numarası → yalnız rakam."""
    head = alias.split("@", 1)[0]
    if alias.endswith(("@g.us", "@lid")) or "-" in head:  # @lid: numarasız WhatsApp hesabı, rakamları numara değil
        return None
    d = re.sub(r"\D", "", head)
    return d if len(d) >= 8 else None


def email_local_name(alias: str) -> str:
    """'asli.kaya@ornek.com' → 'asli kaya'."""
    local = alias.split("@", 1)[0]
    return norm_name(re.sub(r"[._\-+0-9]+", " ", local))


def role_address(alias: str) -> bool:
    """E-posta adresi bir kişinin değil, bir servisin/kurumun ortak adresi mi (no-reply, info, bilgi, uuid…)?"""
    if "@" not in alias:
        return False
    local = alias.split("@", 1)[0].lower()
    flat = re.sub(r"[._+\-]", "", local)
    if "noreply" in flat or "donotreply" in flat or _UUIDISH.match(local):
        return True
    return any(part in ROLE_WORDS for part in re.split(r"[._+\-]+", local) if part)


@dataclass
class Alias:
    key: Key
    person_id: int
    name: str
    norm: str
    book_only: bool = False  # yalnız rehberde: veride olayı yok, ad önerisi üretilmez
    spare: bool = False  # telefonu bilinen hesabın @lid adı: aynı kişide numarası var, ayrıca önerilmez


@dataclass
class Candidate:
    a: Key
    b: Key
    method: str
    confidence: float
    evidence: dict = field(default_factory=dict)
    rank: float = 0.0  # bekleyenlerin sırası: etki × güven (site.evidence)


def load_aliases(conn) -> dict[Key, Alias]:
    out = {}
    book = {r[0] for r in conn.execute("SELECT person_id FROM person_alias WHERE source_kind = 'contacts'")}
    book -= {r[0] for r in conn.execute("SELECT DISTINCT person_id FROM event_person")}
    for pid, sk, alias, name, disp in conn.execute(
            "SELECT pa.person_id, pa.source_kind, pa.alias, pa.name, p.display_name "
            "FROM person_alias pa JOIN person p ON p.id = pa.person_id WHERE p.is_me = 0 "
            "ORDER BY pa.source_kind, pa.alias"):  # sıra sabit: aynı veri her kuruluşta aynı grupları verir
        nm = name or disp or alias
        if sk == "whatsapp" and "@" in nm and nm == alias:  # adsız hesap: kimlik ad değildir
            out[(sk, alias)] = Alias((sk, alias), pid, f"WhatsApp …{alias.split('@', 1)[0][-4:]}", "", pid in book)
            continue
        out[(sk, alias)] = Alias((sk, alias), pid, nm, norm_name(nm), pid in book)
    numbered = {al.person_id for k, al in out.items() if k[0] == "whatsapp" and phone_digits(k[1])}
    for (sk, alias), al in out.items():
        al.spare = sk == "whatsapp" and alias.endswith("@lid") and al.person_id in numbered
    return out


def moved_aliases(conn) -> dict[Key, Key]:
    """Kimliği sonradan belli olan adlar: ('whatsapp', 'export:<ad>') → o hesabın bugünkü takma adı (defter.life)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alias_moved'").fetchone():
        return {}
    return {(k, old): (k, new) for k, old, new in conn.execute("SELECT source_kind, old_alias, alias FROM alias_moved")}


def _pair(a: Key, b: Key) -> tuple[Key, Key]:
    return (a, b) if a <= b else (b, a)


def compute_candidates(aliases: dict[Key, Alias]) -> list[Candidate]:
    """Farklı kaynaklardaki takma adlar arasında öneriler. Aynı kaynak içinde öneri yok
    (WhatsApp'ta iki 'Deniz' iki ayrı numaradır)."""
    best: dict[tuple[Key, Key], Candidate] = {}

    def put(a: Key, b: Key, method: str, conf: float, **ev):
        if a[0] == b[0]:
            return
        a, b = _pair(a, b)
        cur = best.get((a, b))
        if cur is None or conf > cur.confidence:
            best[(a, b)] = Candidate(a, b, method, conf, ev)

    # 1) telefon: WhatsApp JID ↔ rehber numarası (en güvenilir)
    by_phone: dict[str, list[Key]] = defaultdict(list)
    for k in aliases:
        # rehber anahtarı yalnız numaraysa numaradır ('vcf:…'/UID karttaki rakamlar numara değil)
        if k[0] == "whatsapp" or (k[0] == "contacts" and re.fullmatch(r"\+?[\d\s()\-]+", k[1])):
            d = phone_digits(k[1])
            if d:
                by_phone[d[-10:]].append(k)
    for keys in by_phone.values():
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                put(a, b, "contacts_phone", 0.97)

    # 2) isimler: ilk kelimeye göre kovala, kova içinde karşılaştır.
    # Aynı tam ad (en az iki kelime), iki kaynağın her birinde yalnız bir kişide geçiyorsa otomatik birleşir
    # (NAME_EXACT_UNIQUE); bir kaynakta aynı adla iki kişi varsa hangisi olduğu belirsizdir, öneri onay bekler.
    # Bir e-posta takma adının adresinden çıkan ad da ("dilara.ucar@…" → "dilara ucar") o kaynakta sayılır.
    full_names: dict[tuple[str, str], set[int]] = defaultdict(set)
    buckets: dict[str, list[tuple[Alias, str]]] = defaultdict(list)
    for al in aliases.values():
        if al.book_only or al.spare:
            continue
        names = [al.norm]
        if al.key[0] == "email":
            names.append(email_local_name(al.key[1]))
        for n in sorted(set(filter(None, names))):  # sıra süreçten sürece değişmesin
            buckets[n.split()[0]].append((al, n))
        for n in {n.replace(".", "") for n in names if n}:
            full_names[(al.key[0], n)].add(al.person_id)
    # Numaralı kimlikler (WhatsApp numarası, rehberde numarası olan kart): ayrı kişiler ad benzese de ayrıdır
    # (iki WhatsApp numarası gibi). Yoksa rehber aktarımı her kartı aynı adlı öteki numaralarla eşler.
    with_number = {al.person_id for al in aliases.values()
                   if al.key[0] == "phone" or (al.key[0] == "whatsapp" and phone_digits(al.key[1]))}

    def numbered(al: Alias) -> bool:
        if al.key[0] == "whatsapp":
            return phone_digits(al.key[1]) is not None
        return al.key[0] == "phone" or (al.key[0] == "contacts" and al.person_id in with_number)

    for first, items in buckets.items():
        if len(first) < 2:  # tek harf ("e", "x11" → "x") ad değildir
            continue
        if len(items) > 60:  # "ahmet" gibi çok yaygın tek isimde patlamasın
            items = [it for it in items if len(it[1].split()) > 1]
        firsts = defaultdict(int)
        for al, n in items:
            firsts[al.key[0]] += 1
        for i, (a, na) in enumerate(items):
            for b, nb in items[i + 1:]:
                if a.key[0] == b.key[0]:
                    continue
                if (a.person_id != b.person_id and {a.key[0], b.key[0]} & {"contacts", "phone"}
                        and numbered(a) and numbered(b)):
                    continue
                ta, tb = na.replace(".", "").split(), nb.replace(".", "").split()
                via_email = na != a.norm or nb != b.norm  # e-posta adresinden çıkarılan ad
                if na.replace(".", "") == nb.replace(".", "") and len(ta) > 1:
                    name = na.replace(".", "")
                    unique = len(full_names[(a.key[0], name)]) == len(full_names[(b.key[0], name)]) == 1
                    # ortak adres (noreply@github.com, info@…) kişiye otomatik bağlanmaz
                    shared = any(k[0] == "email" and role_address(k[1]) for k in (a.key, b.key))
                    automatic = unique and all(len(part) > 1 for part in ta) and not shared
                    confidence = NAME_EXACT_UNIQUE if automatic else (0.7 if via_email else 0.8)
                    put(a.key, b.key, "email_name" if via_email else "name_exact",
                        confidence,
                        names=[a.name, b.name], unique=unique)
                elif "whatsapp" in (a.key[0], b.key[0]) and {a.key[0], b.key[0]} & {"contacts", "phone"}:
                    continue  # rehber ↔ sohbet: yalnız tam ad eşleşmesi sorulur
                elif len(ta) > 1 and len(tb) > 1 and ta[0] == tb[0] and (
                        ta[1].startswith(tb[1]) or tb[1].startswith(ta[1])):
                    put(a.key, b.key, "name_prefix", 0.6, names=[a.name, b.name])
                elif len(ta) == 1 or len(tb) == 1:
                    # yalnız ilk isim: o kaynakta bu ilk isimle tek kişi varsa daha anlamlı
                    unique = firsts[a.key[0]] == 1 and firsts[b.key[0]] == 1
                    put(a.key, b.key, "first_name", 0.45 if unique else 0.25,
                        names=[a.name, b.name], unique=unique)
    # 3) aynı ad değil ama yakın: sondaki kısa etiket, eksik ikinci isim, uzun sözcükte yazım hatası.
    # Hepsi öneridir (güven eşiğin çok altında); yalnız ilk adı aynı diye önerilmiş çifte daha iyi bir neden verir.
    blocks: dict[str, list[tuple[Alias, list[str], bool]]] = defaultdict(list)
    for al in aliases.values():
        if al.book_only or al.spare or not al.norm:
            continue
        base, tag = name_rules.split_tag(al.name)
        words = (email_local_name(al.key[1]) if al.key[0] == "email" and "@" in al.name else norm_name(base)).replace(".", "").split()
        if len(words) > 1:
            for w in sorted(set(words)):
                blocks[w].append((al, words, tag is not None))
    for items in blocks.values():
        if len(items) > 120:
            continue
        for i, (a, wa, tag_a) in enumerate(items):
            for b, wb, tag_b in items[i + 1:]:
                sources = {a.key[0], b.key[0]}
                if (len(sources) == 1 or a.person_id == b.person_id
                        or ("whatsapp" in sources and sources & {"contacts", "phone"})):
                    continue
                if wa == wb and (tag_a or tag_b):
                    put(a.key, b.key, "name_tag", 0.72, names=[a.name, b.name])
                elif found := name_rules.similar(wa, wb):
                    put(a.key, b.key, *found, names=[a.name, b.name])
    return list(best.values())


def card_candidates(conn, aliases: dict[Key, Alias]) -> list[Candidate]:
    """Aynı rehber kartındaki numara/adres ayrı kişilerdeyse aynı kişi önerisi (ingest'in contact_link tablosu)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_link'").fetchone():
        return []
    out = []
    for card, kind, alias in conn.execute("SELECT card, source_kind, alias FROM contact_link ORDER BY 1, 2, 3"):
        a, b = ("contacts", card), (kind, alias)
        if a in aliases and b in aliases and not (kind == "email" and role_address(alias)):
            out.append(Candidate(*_pair(a, b), "contact_card", 0.97, {"card": aliases[a].name}))
    return out


def read_candidates(conn, aliases: dict[Key, Alias]) -> list[Candidate]:
    """Ingest person_match tablosunu üretiyorsa onu kullan, yoksa hesapla."""
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='person_match'").fetchone()
    if not has:
        return compute_candidates(aliases) + card_candidates(conn, aliases)
    out = []
    for r in conn.execute("SELECT a_kind, a_alias, b_kind, b_alias, method, confidence, evidence "
                          "FROM person_match"):
        a, b = _pair((r[0], r[1]), (r[2], r[3]))
        if a in aliases and b in aliases:
            out.append(Candidate(a, b, r[4], r[5], json.loads(r[6]) if r[6] else {}))
    return out


@dataclass
class Edge:
    a: Key
    b: Key
    via: str               # 'auto' | 'tuna'
    method: str            # öneri yöntemi ya da 'manual'
    confidence: float
    decision_id: int | None = None


class Groups:
    """Union-find; 'different' kısıtlarını grup düzeyinde korur."""

    def __init__(self, keys):
        self.parent = {k: k for k in keys}
        self.members = {k: {k} for k in keys}
        self.blocked: dict[Key, set[Key]] = defaultdict(set)  # takma ad → asla birleşmeyeceği adlar

    def find(self, k: Key) -> Key:
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def block(self, a: Key, b: Key):
        self.blocked[a].add(b)
        self.blocked[b].add(a)

    def conflict(self, ra: Key, rb: Key) -> bool:
        small, big = sorted((self.members[ra], self.members[rb]), key=len)
        return any(self.blocked[m] & big for m in small)

    def union(self, a: Key, b: Key) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.conflict(ra, rb):
            return False
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.members[ra] |= self.members.pop(rb)
        return True


def build(aliases: dict[Key, Alias], candidates: list[Candidate], effective: dict) -> dict:
    """→ {'group_of': Key→kök, 'groups': kök→[Key], 'edges': kök→[Edge], 'status': çift→durum}.

    durum: 'auto' (otomatik birleşti: eşik ya da automatch kararı), 'dismissed' (automatch 'farklı' dedi),
    'same'/'different' (elle), 'pending', 'blocked' (otomatik ama 'different' kısıtı engelledi),
    'implied' (başka bağlarla zaten aynı grupta)."""
    g = Groups(aliases.keys())
    status: dict[tuple[Key, Key], str] = {}
    edges: list[Edge] = []
    for (a, b), d in effective.items():
        if d["verdict"] == "different" and a in aliases and b in aliases:
            g.block(a, b)
    # ingest'in tek kişiye bağladığı adlar (rehber kartının numarası vb.) zaten aynı kayıttır
    first_of: dict[int, Key] = {}
    for k, al in aliases.items():
        g.union(first_of.setdefault(al.person_id, k), k)
    # önce Tuna'nın 'same' kararları (eski → yeni), sonra otomatikler (güvenli → az güvenli)
    for (a, b), d in sorted(effective.items(), key=lambda kv: kv[1]["id"]):
        if d["verdict"] == "same" and a in aliases and b in aliases:
            if g.union(a, b):
                if d.get("actor") == "auto":
                    edges.append(Edge(a, b, "auto", d.get("method") or "auto", d.get("confidence") or 0.0, d["id"]))
                else:
                    edges.append(Edge(a, b, "tuna", "manual", 1.0, d["id"]))
    cands = sorted(candidates, key=lambda c: -c.confidence)
    for c in cands:
        d = effective.get((c.a, c.b))
        if d:
            if d.get("actor") == "auto":  # automatch kararı: elle karardan ayrı görünsün
                status[(c.a, c.b)] = "auto" if d["verdict"] == "same" else "dismissed"
                continue
            status[(c.a, c.b)] = d["verdict"]
            if d["verdict"] == "same":
                for e in edges:
                    if (e.a, e.b) == (c.a, c.b):
                        e.method, e.confidence = c.method, c.confidence
            continue
        if c.confidence >= AUTO_MIN:
            if g.find(c.a) == g.find(c.b):
                status[(c.a, c.b)] = "implied"
            elif g.union(c.a, c.b):
                status[(c.a, c.b)] = "auto"
                edges.append(Edge(c.a, c.b, "auto", c.method, c.confidence))
            else:
                status[(c.a, c.b)] = "blocked"
    for c in cands:
        if (c.a, c.b) not in status:
            ra, rb = g.find(c.a), g.find(c.b)
            # iki grup arasında 'farklı' kararı varsa bu çift de sorulmaz ('aynı' cevabı uygulanamazdı)
            status[(c.a, c.b)] = "implied" if ra == rb else "blocked" if g.conflict(ra, rb) else "pending"
    group_of = {k: g.find(k) for k in aliases}
    groups: dict[Key, list[Key]] = defaultdict(list)
    for k, r in group_of.items():
        groups[r].append(k)
    gedges: dict[Key, list[Edge]] = defaultdict(list)
    for e in edges:
        gedges[group_of[e.a]].append(e)
    return {"group_of": group_of, "groups": dict(groups), "edges": dict(gedges), "status": status}


def group_name(keys: list[Key], aliases: dict[Key, Alias]) -> str:
    def rank(k):
        al = aliases[k]
        return (NAME_RANK.get(k[0], 9), -len(al.norm.split()), al.name)
    return aliases[min(keys, key=rank)].name
