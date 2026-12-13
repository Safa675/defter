"""A contact card naming an existing e-mail person and WhatsApp person joins them (all names synthetic)."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "third_party" / "cfv" / "src" / "site"))

from cfv import db
from cfv_site import match
from cfv_site.data import Store
from cfv_site.decisions import Decisions, ordered
from defter import life

MAIL = ("email", "mavi.k@example.invalid")
CHAT = ("whatsapp", "905000000001@s.whatsapp.net")
ROLE = ("email", "info@example.invalid")

CARDS = """BEGIN:VCARD
VERSION:3.0
FN:Deniz Aksoy
TEL:+90 500 000 00 01
EMAIL:mavi.k@example.invalid
EMAIL:info@example.invalid
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Ada Nur
TEL:0500 000 00 09
END:VCARD
"""


def build_store(tmp_path):
    path = db.init_db(tmp_path / "cfv.sqlite")
    conn = sqlite3.connect(path)
    src = conn.execute("INSERT INTO source (kind, raw_path, imported_at, importer) "
                       "VALUES ('t', 'x', '2026-01-01', 't')").lastrowid
    people = [(*MAIL, MAIL[1]), (*CHAT, "Mavi"), (*ROLE, "Info Desk"), ("email", "ada.other@example.invalid", "Ada")]
    for n, (kind, alias, name) in enumerate(people):
        pid = conn.execute("INSERT INTO person (display_name) VALUES (?)", (name,)).lastrowid
        conn.execute("INSERT INTO person_alias VALUES (?,?,?,?)", (pid, kind, alias, name))
        eid = conn.execute("INSERT INTO event (source_id, external_id, kind, start_utc, local_date) VALUES (?,?,?,?,?)",
                           (src, f"e{n}", kind, "2026-01-01T00:00:00Z", "2026-01-01")).lastrowid
        conn.execute("INSERT INTO event_person VALUES (?,?,?,1.0)", (eid, pid, "sender"))
    (tmp_path / "contacts").mkdir()
    (tmp_path / "contacts" / "all.vcf").write_text(CARDS, encoding="utf-8")
    stats = life.ingest_contacts(conn, tmp_path / "contacts")
    conn.commit()
    conn.close()
    store = Store(path, Decisions(tmp_path / "decisions.sqlite"), require_synthetic=False, life_dir=tmp_path / "life")
    return store, stats


def test_card_joins_email_and_whatsapp_and_can_be_split(tmp_path):
    store, stats = build_store(tmp_path)
    assert stats["linked"] == 2  # the personal address and the role address; the latter is ignored by matching
    model = store.model()
    assert model.canon_of_key[MAIL] == model.canon_of_key[CHAT]
    assert model.canon_of_key[ROLE] != model.canon_of_key[CHAT]
    card = next(k for k in model.members[model.canon_of_key[MAIL]] if k[0] == "contacts")
    assert model.status[ordered(card, MAIL)] == "auto"
    assert model.name[model.canon_of_key[MAIL]] == "Deniz Aksoy"

    store.decisions.add(card, MAIL, "different")  # "Ayır" stays possible
    split = store.model()
    assert split.canon_of_key[MAIL] != split.canon_of_key[CHAT]


def test_address_book_only_people_suggest_nothing(tmp_path):
    store, _ = build_store(tmp_path)
    model = store.model()
    # "Ada Nur" is only in the address book: no suggestion against the e-mail sender "Ada".
    assert not [c for c in model.candidates if "Ada Nur" in {model.aliases[c.a].name, model.aliases[c.b].name}]
    assert all(c.method != "contacts_phone" or match.phone_digits(c.a[1]) for c in model.candidates)


def test_a_card_is_not_compared_with_other_numbers(tmp_path):
    aliases = {}
    for n, (kind, key, name) in enumerate([
            ("contacts", "vcf:aaa", "Ahmet Avcı"), ("whatsapp", "905000000021@s.whatsapp.net", "Ahmet Avcı"),
            ("whatsapp", "905000000022@s.whatsapp.net", "Ahmet"), ("email", "ahmet.avci@example.invalid", "Ahmet Avcı")]):
        pid = 1 if n < 2 else n  # the card and its own number are one person
        aliases[(kind, key)] = match.Alias((kind, key), pid, name, match.norm_name(name))
    pairs = {(c.a, c.b) for c in match.compute_candidates(aliases)}
    other = ("whatsapp", "905000000022@s.whatsapp.net")
    assert ordered(("contacts", "vcf:aaa"), other) not in pairs
    assert ordered(("contacts", "vcf:aaa"), ("email", "ahmet.avci@example.invalid")) in pairs


def test_cards_do_not_ask_again_or_guess_from_a_first_name():
    def alias(kind, key, name, pid):
        return match.Alias((kind, key), pid, name, match.norm_name(name))

    mail = alias("email", "noreply@example.invalid", "Mira Kurt", 1)
    chat = alias("whatsapp", "905000000031@s.whatsapp.net", "Mira Kurt", 2)
    card = alias("contacts", "vcf:bbb", "Mira Kurt", 2)  # the card of the chat's number
    export = alias("whatsapp", "export:Mira", "Mira", 3)
    aliases = {x.key: x for x in (mail, chat, card, export)}
    cands = match.compute_candidates(aliases)
    assert ordered(card.key, export.key) not in {(c.a, c.b) for c in cands}

    result = match.build(aliases, cands, {ordered(mail.key, chat.key): {"id": 1, "verdict": "different"}})
    assert result["status"][ordered(card.key, mail.key)] == "blocked"
