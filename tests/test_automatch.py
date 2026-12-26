"""Otomatik eşleştirme (cfv_site.automatch) — tamamen sentetik kişiler, adresler ve numaralar."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


import pytest

from defter.timeline import db
from defter.site import automatch, match
from defter.site.data import Store
from defter.site.decisions import Decisions, ordered


class Life:
    """Küçük bir cfv.sqlite: kişiler, takma adlar ve onların mesajları."""

    def __init__(self, path: Path):
        self.path = db.init_db(path)
        self.conn = sqlite3.connect(self.path)
        self.src = self.conn.execute(
            "INSERT INTO source (kind, raw_path, imported_at, importer) VALUES ('test', 'x', '2026-01-01', 't')"
        ).lastrowid
        self.n = 0

    def person(self, kind: str, alias: str, name: str, *messages: str) -> tuple[str, str]:
        pid = self.conn.execute("INSERT INTO person (display_name) VALUES (?)", (name,)).lastrowid
        self.conn.execute("INSERT INTO person_alias VALUES (?,?,?,?)", (pid, kind, alias, name))
        for text in messages:
            self.n += 1
            eid = self.conn.execute(
                "INSERT INTO event (source_id, external_id, kind, start_utc, local_date, title, body) "
                "VALUES (?,?,?,?,?,?,?)",
                (self.src, f"e{self.n}", kind, "2026-03-01T10:00:00Z", "2026-03-01", "konu", text)).lastrowid
            self.conn.execute("INSERT INTO event_person VALUES (?,?,?,1.0)", (eid, pid, "sender"))
        return kind, alias

    def close(self) -> Path:
        self.conn.commit()
        self.conn.close()
        return self.path


@pytest.fixture
def world(tmp_path):
    life = Life(tmp_path / "cfv.sqlite")
    k = {
        # telefon bir e-postanın imzasında geçiyor → aynı kişi
        "sefik_mail": life.person("email", "sefik@example.invalid", "Şefik Alp Çerçioğlu",
                                  "Selamlar,\nŞefik\nTel: +90 (500) 000 11 22"),
        "sefik_chat": life.person("whatsapp", "905000001122@s.whatsapp.net", "Sefik Alp 409"),
        # e-posta adresi kişinin kendi WhatsApp mesajında → aynı kişi
        "asli_mail": life.person("email", "asli.k@example.invalid", "Aslı Kaya"),
        "asli_chat": life.person("whatsapp", "905000001133@s.whatsapp.net", "Aslı",
                                 "dosyayı ASLI.K@example.invalid adresine atar mısın"),
        # ortak servis adresi: görünen ad bir kişininki ama adres değil
        "tuna_mail": life.person("email", "invitations@service.example.invalid", "Tuna Basar"),
        "tuna_chat": life.person("whatsapp", "905000001144@s.whatsapp.net", "Tuna"),
        "mirza_mail": life.person("email", "noreply@code.example.invalid", "Mirza İşi"),
        "mirza_chat": life.person("whatsapp", "905000001155@s.whatsapp.net", "Mirza Isi"),
        # aynı ilk ad, örtüşmeyen soyad → farklı
        "omer_mail": life.person("email", "omer@example.invalid", "Omer Say"),
        "omer_chat": life.person("whatsapp", "905000001166@s.whatsapp.net", "Ömer Baltacı"),
        # e-posta kişisi zaten başka bir numarayla bağlı (tam ad, tek kişi) → ikinci "Can" başka biri
        "can_mail": life.person("email", "can.demir@example.invalid", "Can Demir"),
        "can_chat": life.person("whatsapp", "905000001177@s.whatsapp.net", "Can Demir"),
        "can_other": life.person("whatsapp", "905000001188@s.whatsapp.net", "Can"),
        # yalnız ilk ad: kanıt yok, sahibine kalır
        "ece_mail": life.person("email", "ece.iyiel@example.invalid", "Ece Iyiel"),
        "ece_chat": life.person("whatsapp", "905000001199@s.whatsapp.net", "Ece"),
        # soyadları çatışıyor ama sahibi elle 'aynı' dedi; ikinci çifti elle verip geri aldı
        "deniz_mail": life.person("email", "deniz@example.invalid", "Deniz Kaya"),
        "deniz_chat": life.person("whatsapp", "905000001200@s.whatsapp.net", "Deniz Koç"),
        "selin_mail": life.person("email", "selin@example.invalid", "Selin Ak"),
        "selin_chat": life.person("whatsapp", "905000001211@s.whatsapp.net", "Selin Ok"),
        # tek harf ad değildir: aday bile olmamalı
        "e_mail": life.person("email", "bilgi@gov.example.invalid", "e-Kapı"),
        "e_chat": life.person("whatsapp", "905000001222@s.whatsapp.net", "e"),
    }
    path = life.close()
    decisions = Decisions(path.parent / "decisions.sqlite")
    decisions.add(k["deniz_mail"], k["deniz_chat"], "same")
    decisions.undo(decisions.add(k["selin_mail"], k["selin_chat"], "different"))
    store = Store(path, decisions, require_synthetic=False, life_dir=path.parent / "life")
    return store, k


def status(store, a, b):
    return store.model().status.get(ordered(a, b))


def test_role_address():
    for addr in ("noreply@github.com", "no-reply@teams.mail.microsoft", "15.415.1x-no-reply@courseupdates.edx.org",
                 "info@girisimciler.co", "bilgi@nutriking.com.tr", "invitations@linkedin.com", "feedback@cusrev.com",
                 "78e32764-9651-4942-b1eb-401af6a32090@plat.example"):
        assert match.role_address(addr), addr
    for addr in ("cercioglusefik@gmail.com", "kaan.gunal@acibadem.com", "omer@talp.ai", "dilara.ucar@ucar-hukuk.com",
                 "export:Ece", "905000001122@s.whatsapp.net"):
        assert not match.role_address(addr), addr


def test_shared_address_and_single_letter_names_are_not_auto_candidates(world):
    store, k = world
    m = store.model()
    assert ordered(k["e_mail"], k["e_chat"]) not in m.status
    cand = {(c.a, c.b): c for c in m.candidates}[ordered(k["mirza_mail"], k["mirza_chat"])]
    assert cand.method == "name_exact" and cand.confidence < match.AUTO_MIN
    assert status(store, k["can_mail"], k["can_chat"]) == "auto"  # tam ad, tek kişi: eski kural sürüyor


def test_resolve_proposes_only_with_evidence(world):
    store, k = world
    props = {ordered(p.a, p.b): p for p in automatch.resolve(store)}
    expect = {
        ("sefik_mail", "sefik_chat"): ("same", "email_phone"),
        ("asli_mail", "asli_chat"): ("same", "whatsapp_email"),
        ("tuna_mail", "tuna_chat"): ("different", "role_address"),
        ("mirza_mail", "mirza_chat"): ("different", "role_address"),
        ("omer_mail", "omer_chat"): ("different", "surname_conflict"),
        ("can_mail", "can_other"): ("different", "other_number"),
    }
    got = {pair: (props[ordered(k[pair[0]], k[pair[1]])].verdict, props[ordered(k[pair[0]], k[pair[1]])].method)
           for pair in expect}
    assert got == expect
    assert len(props) == len(expect)  # Ece (yalnız ilk ad), elle verilmiş ve geri alınmış çiftler yok
    assert props[ordered(k["sefik_mail"], k["sefik_chat"])].evidence == {"phone_suffix": "1122"}


def test_dry_run_writes_nothing(world):
    store, k = world
    before = store.decisions.path.read_bytes()
    props, counts_before, counts_after = automatch.dry_run(store)
    assert len(props) == 6
    assert store.decisions.path.read_bytes() == before
    assert counts_before["pending"] - counts_after["pending"] == 6
    assert status(store, k["tuna_mail"], k["tuna_chat"]) == "pending"


def test_apply_is_recorded_reversible_and_respects_hand_decisions(world):
    store, k = world
    hand = [dict(r) for r in store.decisions.all()]
    automatch.run(store, "auto-test")
    rows = store.decisions.all()
    auto = [r for r in rows if r["actor"] == "auto"]
    assert len(auto) == 6 and {r["batch"] for r in auto} == {"auto-test"}
    assert all(r["method"] and r["confidence"] >= automatch.AUTO_DIFFERENT_MIN for r in auto)
    assert [r for r in rows if r["actor"] is None] == hand  # elle kararlar aynen duruyor

    m = store.model()
    assert m.canon_of_key[k["sefik_mail"]] == m.canon_of_key[k["sefik_chat"]]
    assert status(store, k["sefik_mail"], k["sefik_chat"]) == "auto"
    assert status(store, k["tuna_mail"], k["tuna_chat"]) == "dismissed"
    assert status(store, k["deniz_mail"], k["deniz_chat"]) == "same"
    assert status(store, k["selin_mail"], k["selin_chat"]) == "pending"
    assert status(store, k["ece_mail"], k["ece_chat"]) == "pending"
    assert [x["a"]["name"] for x in store.matches("dismissed")["items"]]
    edge = next(e for e in m.edges[m.group_of[k["sefik_mail"]]] if e.via == "auto")
    assert edge.method == "email_phone" and edge.decision_id
    hist = {h["id"]: h for h in store.matches("all")["history"]}
    assert {h["actor"] for h in hist.values()} == {None, "auto"}

    assert automatch.run(store, "auto-again") == []  # sabit nokta: ikinci çalışma bir şey yazmaz
    assert store.decisions.undo_batch("auto-test") == 6
    assert status(store, k["tuna_mail"], k["tuna_chat"]) == "pending"
    assert store.model().canon_of_key[k["sefik_mail"]] != store.model().canon_of_key[k["sefik_chat"]]
    assert automatch.resolve(store) == []  # geri alınan otomatik karar bir daha uygulanmaz
    assert [r for r in store.decisions.all() if r["actor"] is None] == hand


def test_old_decisions_file_is_read_only_until_written(tmp_path):
    path = tmp_path / "decisions.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE decision (id INTEGER PRIMARY KEY, at TEXT NOT NULL, a_kind TEXT NOT NULL,
        a_alias TEXT NOT NULL, b_kind TEXT NOT NULL, b_alias TEXT NOT NULL, verdict TEXT NOT NULL, undone_at TEXT,
        note TEXT);
        INSERT INTO decision VALUES (1, '2026-01-01T00:00:00Z', 'email', 'a@example.invalid', 'whatsapp', 'x', 'same',
        NULL, NULL);""")
    conn.close()
    before = path.read_bytes()
    d = Decisions(path)
    assert d.all()[0]["actor"] is None and d.touched() == {(("email", "a@example.invalid"), ("whatsapp", "x"))}
    assert path.read_bytes() == before
    d.add(("email", "b@example.invalid"), ("whatsapp", "y"), "different", actor="auto", method="role_address",
          confidence=0.95, batch="auto-x")
    rows = d.all()
    assert rows[0]["actor"] is None and rows[1]["actor"] == "auto" and rows[1]["batch"] == "auto-x"


def test_ai_matcher_settles_ambiguous_pairs_caches_unsure_and_is_reversible(world, tmp_path, monkeypatch):
    import sys

    store, k = world
    # First settle deterministic pairs; ece (untouched) and selin (manually undone) remain pending.
    automatch.run(store, "auto-det")
    assert status(store, k["ece_mail"], k["ece_chat"]) == "pending"
    assert status(store, k["selin_mail"], k["selin_chat"]) == "pending"

    calls = tmp_path / "calls.txt"
    fake = tmp_path / "fake_ai.py"
    fake.write_text(
        "import json, re, sys\n"
        "prompt = sys.stdin.read()\n"
        f"open({str(calls)!r}, 'a').write('1\\n')\n"
        "decs = []\n"
        r"for m in re.finditer(r'\[(\d+)\] candidate_rule=.*?(?=\n\[\d+\]|\Z)', prompt, re.S):" + "\n"
        "    idx, blk = int(m.group(1)), m.group(0)\n"
        "    if 'ece' in blk.lower():\n"
        "        decs.append({'id': idx, 'verdict': 'same', 'confidence': 0.91, 'reason': 'same project context'})\n"
        "    else:\n"
        "        decs.append({'id': idx, 'verdict': 'unsure', 'confidence': 0.4, 'reason': 'too little context'})\n"
        "print(json.dumps({'decisions': decs}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DEFTER_AI_MATCH_CMD", f"{sys.executable} {fake}")

    applied = automatch.run(store, "auto-ai-1", use_ai=True)
    # selin was manually undone so AI must never touch it; ece gets settled as 'same'
    assert len(applied) == 1 and applied[0].method == "ai_context" and applied[0].verdict == "same"
    assert status(store, k["ece_mail"], k["ece_chat"]) == "auto"
    assert status(store, k["selin_mail"], k["selin_chat"]) == "pending"
    row = next(r for r in store.decisions.all() if r["batch"] == "auto-ai-1")
    assert row["actor"] == "auto" and row["method"] == "ai_context" and "same project context" in (row["note"] or "")

    # Undo cleanly reverses the AI batch and prevents AI from re-applying it
    assert store.decisions.undo_batch("auto-ai-1") == 1
    assert status(store, k["ece_mail"], k["ece_chat"]) == "pending"
    assert automatch.resolve_ai(store) == []

    # Separate clean pair with 'unsure' verdict gets cached so a second run makes zero AI calls
    life2 = Life(tmp_path / "cfv2.sqlite")
    life2.person("email", "mert@example.invalid", "Mert Kaya", "merhaba")
    life2.person("whatsapp", "905000009999@s.whatsapp.net", "Mert", "selam")
    s2 = Store(life2.close(), Decisions(tmp_path / "d2.sqlite"), require_synthetic=False, life_dir=tmp_path / "life2")
    calls.unlink()
    assert automatch.run(s2, "auto-ai-unsure-1", use_ai=True) == []
    assert len(calls.read_text().splitlines()) == 1
    assert automatch.run(s2, "auto-ai-unsure-2", use_ai=True) == []
    assert len(calls.read_text().splitlines()) == 1


def _fake_agy(tmp_path, monkeypatch, *, signed_in: bool, reply: str = "{}"):
    """An agy stand-in on DEFTER_AGY_BIN that logs its arguments; signed out, `login --status` exits 1."""
    log, exe = tmp_path / "agy-calls.jsonl", tmp_path / "agy"
    exe.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:] == ['login', '--status']:\n"
        f"    sys.exit({0 if signed_in else 1})\n"
        f"print({reply!r})\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.delenv("DEFTER_AI_MATCH_CMD", raising=False)
    monkeypatch.setenv("DEFTER_AGY_BIN", str(exe))
    return lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def test_ai_step_is_skipped_quietly_when_agy_is_signed_out_or_offline(world, tmp_path, monkeypatch, capsys):
    store, k = world
    calls = _fake_agy(tmp_path, monkeypatch, signed_in=False)
    applied = automatch.run(store, "auto-offline", use_ai=True)
    assert applied and all(p.method != "ai_context" for p in applied)  # the deterministic rules still ran
    assert calls() == [["login", "--status"]]  # never `agy -p`, which would open a sign-in tab
    assert "AI step skipped" in capsys.readouterr().err
    assert status(store, k["ece_mail"], k["ece_chat"]) == "pending"
    assert not automatch._ai_cache_path(store).exists()  # not remembered as unsure: the next run asks again


def test_agy_gets_the_model_id_and_the_prompt(world, tmp_path, monkeypatch):
    store, _ = world
    calls = _fake_agy(tmp_path, monkeypatch, signed_in=True, reply='{"decisions": []}')
    automatch.run(store, "auto-agy", use_ai=True)
    first, args = calls()
    assert first == ["login", "--status"]
    assert args[args.index("--model") + 1] == automatch.AI_MODEL
    assert " " not in automatch.AI_MODEL  # an id from `agy models`, not a display name
    assert args[args.index("-p") + 1].startswith(automatch.AI_PROMPT[:40])
