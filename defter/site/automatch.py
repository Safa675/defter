"""Bekleyen eşleşme önerilerini deterministik kanıtla karara bağlar (otomatik eşleştirme).

Yalnız 'bekliyor' durumundaki öneriler ele alınır. Kurallar, sırayla:
  role_address      e-posta tarafı ortak/servis adresi (noreply@, info@, bilgi@, invitations@…) → farklı
  email_phone       WhatsApp numarası o adresten gelen bir e-postanın içinde geçiyor             → aynı
  whatsapp_email    e-posta adresi o WhatsApp kişisinin kendi mesajında geçiyor                  → aynı
  surname_conflict  ilk adlar aynı, soyadlar hiç örtüşmüyor (Ceren İnce ↔ Ceren Gibyeli)         → farklı
  other_number      karşı tarafın grubunda zaten başka bir WhatsApp numarası var, kanıt yalnız ad → farklı
Hiçbiri tutmazsa öneri bekler (yalnız ilk ad gibi belirsiz kanıt): sahibi karar verir.

Yanlış 'farklı' kararın bedeli eşleştirme öncesi durumdur (iki ayrı kişi); yanlış 'aynı' iki insanın kaydını
karıştırır. Bu yüzden 'aynı' için eşik daha yüksektir ve yalnız telefon/e-posta gibi kesin bir eşleşmeyle verilir.

Kararlar decisions.sqlite'a actor='auto', yöntem, güven ve çalışma kimliği (batch) ile yazılır; tek tek ya da
`--undo BATCH` ile toplu geri alınır. Herhangi bir karar satırı olan çifte (elle ya da otomatik, geri alınmış olsa
bile) bir daha dokunulmaz: sahibinin kararı ve geri aldığı otomatik karar korunur.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import tempfile
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

from defter.site import match
from defter.site.decisions import Decisions, ordered

AUTO_SAME_MIN = 0.95
AUTO_DIFFERENT_MIN = 0.85
NAME_METHODS = {"name_exact", "name_prefix", "first_name", "email_name"}
PHONE_RE = re.compile(r"\+?\d[\d\s().\-]{8,18}\d")


@dataclass
class Proposal:
    a: match.Key
    b: match.Key
    verdict: str
    method: str
    confidence: float
    names: tuple[str, str]
    candidate: str  # önerinin kendi yöntemi
    evidence: dict = field(default_factory=dict)


def _last10(digits: str | None) -> str | None:
    return digits[-10:] if digits and len(digits) >= 10 else None


def _texts(conn, person_id: int, kind: str, role: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT coalesce(e.title, '') || ' ' || coalesce(e.body, '') FROM event_person ep "
        "JOIN event e ON e.id = ep.event_id WHERE ep.person_id = ? AND e.kind = ? AND ep.role = ?",
        (person_id, kind, role))]


def phones_in(texts: list[str]) -> set[str]:
    out = set()
    for t in texts:
        for m in PHONE_RE.findall(t):
            d = re.sub(r"\D", "", m)
            if 10 <= len(d) <= 13:
                out.add(d[-10:])
    return out


def name_tokens(al: match.Alias) -> list[list[str]]:
    """Adın sözcükleri; ad yalnız bir adresse adresten çıkan ad da ('dilara.ucar@…' → dilara ucar)."""
    forms = [al.norm.replace(".", " ")]
    if al.key[0] == "email" and ("@" in al.name or not al.norm):
        forms.append(match.email_local_name(al.key[1]))
    return [f.split() for f in forms if f.split()]


def surname_conflict(x: match.Alias, y: match.Alias) -> bool:
    """İlk adlar aynı, iki tarafta da soyad var ve hiçbir soyad sözcüğü ötekiyle aynı ya da öneki değil."""
    def clash(ta: list[str], tb: list[str]) -> bool:
        ra, rb = ta[1:], tb[1:]
        if ta[0] != tb[0] or not ra or not rb:
            return False
        return not any(p == q or p.startswith(q) or q.startswith(p) for p in ra for q in rb)
    pairs = [(ta, tb) for ta in name_tokens(x) for tb in name_tokens(y)]
    return bool(pairs) and all(clash(ta, tb) for ta, tb in pairs)


def resolve(store, model=None) -> list[Proposal]:
    """Modelin bekleyen önerileri için öneri-karar listesi (yazmaz)."""
    m = model or store.model()
    touched = store.decisions.touched()
    out: list[Proposal] = []
    with closing(store.conn()) as conn:
        for c in m.candidates:
            if m.status.get((c.a, c.b)) != "pending" or ordered(c.a, c.b) in touched:
                continue
            x, y = m.aliases[c.a], m.aliases[c.b]

            def propose(verdict, method, confidence, **evidence):
                out.append(Proposal(c.a, c.b, verdict, method, confidence, (x.name, y.name), c.method, evidence))

            mail = next((k for k in (c.a, c.b) if k[0] == "email"), None)
            chat = next((k for k in (c.a, c.b) if k[0] == "whatsapp"), None)
            if mail and match.role_address(mail[1]):
                propose("different", "role_address", 0.95, address=mail[1])
                continue
            if mail and chat:
                pm, pc = m.aliases[mail].person_id, m.aliases[chat].person_id
                phone = _last10(match.phone_digits(chat[1]))
                if phone and phone in phones_in(_texts(conn, pm, "email", "sender")):
                    propose("same", "email_phone", 0.97, phone_suffix=phone[-4:])
                    continue
                needle = mail[1].lower()
                if any(needle in t.lower() for t in _texts(conn, pc, "whatsapp", "sender")):
                    propose("same", "whatsapp_email", 0.97, address=mail[1])
                    continue
            if c.method not in NAME_METHODS:
                continue
            if surname_conflict(x, y):
                propose("different", "surname_conflict", 0.9)
                continue
            # bir insanın tek WhatsApp numarası olur: karşı grup başka numarayla zaten bağlıysa bu başka biridir
            for own, other in ((c.a, c.b), (c.b, c.a)):
                phone = _last10(match.phone_digits(own[1])) if own[0] == "whatsapp" else None
                if not phone:
                    continue
                cid = m.canon_of_key[other]
                taken = {_last10(match.phone_digits(k[1])) for k in m.members[cid] if k[0] == "whatsapp"} - {None}
                if taken and phone not in taken:
                    propose("different", "other_number", 0.88, linked_suffix=sorted(t[-4:] for t in taken))
                    break
    return out


def accepted(p: Proposal) -> bool:
    return p.confidence >= (AUTO_SAME_MIN if p.verdict == "same" else AUTO_DIFFERENT_MIN)


def apply(store, proposals: list[Proposal], batch: str) -> list[int]:
    ids = []
    for p in proposals:
        if accepted(p):
            ids.append(store.decisions.add(p.a, p.b, p.verdict, f"automatch: {p.method}", actor="auto",
                                           method=p.method, confidence=p.confidence, batch=batch))
    return ids


def run(store, batch: str, max_rounds: int = 4) -> list[Proposal]:
    """Kurallar sabit noktaya kadar: bir 'aynı' kararı grupları değiştirip yeni kanıt doğurabilir."""
    done: list[Proposal] = []
    for _ in range(max_rounds):
        props = [p for p in resolve(store) if accepted(p)]
        if not props:
            break
        apply(store, props, batch)
        done += props
    return done


def new_batch() -> str:
    return "auto-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def counts(store) -> dict:
    out: dict[str, int] = {}
    for x in store.grouped_candidates(store.model()):
        out[x["status"]] = out.get(x["status"], 0) + 1
    return out


def dry_run(store) -> tuple[list[Proposal], dict, dict]:
    """Gerçek karar dosyasına dokunmadan: geçici kopyaya uygular, önerileri ve önce/sonra sayıları döner."""
    from defter.site.data import Store

    before = counts(store)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "decisions.sqlite"
        if store.decisions.path.exists():
            shutil.copy2(store.decisions.path, copy)
        sim = Store(store.db_path, Decisions(copy), require_synthetic=store.require_synthetic,
                    life_dir=store.life_dir)
        props = run(sim, "dry-run")
        after = counts(sim)
    return props, before, after


def describe(store, props: list[Proposal]) -> list[dict]:
    m = store.model()
    return [{**asdict(p), "a": store.alias_view(m, p.a), "b": store.alias_view(m, p.b),
             "label": match.METHOD_LABEL.get(p.method, p.method)} for p in props]


def cli(apply_now: bool, undo: str | None, as_json: bool) -> int:
    from defter.site.data import Store

    store = Store()
    if undo:
        n = store.decisions.undo_batch(undo)
        print(f"{undo}: {n} otomatik karar geri alındı")
        return 0
    if apply_now:
        before = counts(store)
        batch = new_batch()
        props = run(store, batch)
        after = counts(store)
    else:
        props, before, after = dry_run(store)
        batch = None
    rows = describe(store, props)
    if as_json:
        print(json.dumps({"applied": apply_now, "batch": batch, "before": before, "after": after, "decisions": rows},
                         ensure_ascii=False, indent=1))
        return 0
    for r in sorted(rows, key=lambda r: (r["verdict"], r["method"], r["a"]["name"])):
        print(f"{'AYNI ' if r['verdict'] == 'same' else 'FARKLI'} %{round(r['confidence'] * 100):3d} "
              f"{r['label']:24} {r['a']['name']} [{r['a']['kind']} {r['a']['shown']}] ↔ "
              f"{r['b']['name']} [{r['b']['kind']} {r['b']['shown']}]")
    verb = f"uygulandı, batch={batch}" if apply_now else "deneme (yazılmadı)"
    print(f"{len(rows)} karar {verb}; bekleyen {before.get('pending', 0)} → {after.get('pending', 0)}")
    return 0
