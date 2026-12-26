"""WhatsApp accounts without a phone number keep their @lid identity (every name, number and message is made up)."""
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from defter.site import automatch, match
from defter.site.data import Store
from defter.site.decisions import Decisions, ordered
from defter.store import refresh
from defter.whatsapp_web import clean_name, merge_web_messages, normalize_web_message

T0 = 1793606400
LID, LID2 = "111000111@lid", "222000222@lid"
PHONE = "905320001122@s.whatsapp.net"
MAIL = ("email", "mira.deniz@example.invalid")


def message(n, name, *, jid=LID, phone=None, chat="Ekip Grubu", dm=False, text=None, from_me=False):
    chat_jid = jid if dm else "77@g.us"
    return {"id": f"{'true' if from_me else 'false'}_{chat_jid}_{n}", "t": T0 + n * 60, "chat_jid": chat_jid,
            "chat": name if dm else chat, "chat_type": "dm" if dm else "group", "from_me": from_me,
            "sender": None if from_me else name, "sender_jid": None if from_me else jid, "phone": phone,
            "type": "chat", "text": text or f"mesaj {n}"}


class Box:
    def __init__(self, tmp: Path):
        self.tmp, self.life, self.db = tmp, tmp / "life", tmp / "cfv.sqlite"
        (self.life / "whatsapp").mkdir(parents=True)
        self.decisions = Decisions(tmp / "decisions.sqlite")

    def sync(self, *messages, rebuild=False):
        merge_web_messages(self.life / "whatsapp", list(messages))
        if rebuild:
            self.db.unlink()
        refresh(self.db, self.tmp / "vault", life=self.life)

    def rows(self, sql, *args):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql, args).fetchall()

    def aliases(self):
        out = {}
        for pid, alias in self.rows("SELECT person_id, alias FROM person_alias WHERE source_kind='whatsapp'"):
            out.setdefault(pid, set()).add(alias)
        return sorted(map(sorted, out.values()))

    def store(self):
        return Store(self.db, self.decisions, require_synthetic=False, life_dir=self.life)


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_lid_only_sender_keeps_one_identity_through_a_name_change_and_reingest(box):
    box.sync(message(1, "Mira"))
    assert box.aliases() == [[LID]]
    person = box.rows("SELECT id FROM person")
    box.sync(message(2, "Mira ✨ yeni"))
    assert box.aliases() == [[LID]]
    assert box.rows("SELECT id FROM person") == person
    assert box.rows("SELECT display_name FROM person") == [("Mira ✨ yeni",)]  # the newest name is shown
    assert box.rows("SELECT count(DISTINCT person_id), count(*) FROM event_person") == [(1, 2)]


def test_two_accounts_with_the_same_name_stay_two_people(box):
    box.sync(message(1, "Ada"), message(2, "Ada", jid=LID2), message(3, "Ada", jid="3@lid", phone="+905320001122"))
    assert box.aliases() == [[LID], [LID2], sorted(["3@lid", PHONE])]


def test_a_phone_found_later_joins_the_lid_without_a_duplicate(box):
    box.sync(message(1, "Mira"), message(2, "Mira", dm=True))
    assert box.aliases() == [[LID]]
    box.sync(message(3, "Mira Deniz", phone="+90 532 000 11 22"))
    assert box.aliases() == [sorted([LID, PHONE])]
    assert box.rows("SELECT count(*) FROM person") == [(1,)]
    assert box.rows("SELECT count(DISTINCT person_id), count(*) FROM event_person") == [(1, 3)]  # old messages too


def test_a_phone_that_already_has_a_contact_card_takes_the_lid_over(box):
    (box.life / "contacts").mkdir()
    (box.life / "contacts" / "c.vcf").write_text(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Mira Deniz\nTEL:+90 532 000 11 22\nUID:u1\nEND:VCARD\n", encoding="utf-8")
    box.sync(message(1, "mir"))
    assert box.rows("SELECT count(*) FROM person") == [(2,)]
    box.sync(message(2, "mir", phone="+905320001122"))
    assert box.rows("SELECT count(*) FROM person") == [(1,)]
    assert box.rows("SELECT display_name FROM person") == [("Mira Deniz",)]


def test_a_later_sync_without_the_phone_does_not_forget_it(box):
    box.sync(message(1, "Mira", phone="+905320001122"))
    box.sync(message(1, "Mira"))
    assert box.aliases() == [sorted([LID, PHONE])]


def test_text_export_of_a_lid_chat_joins_the_same_person(box):
    (box.life / "whatsapp" / "WhatsApp Chat with Mira.txt").write_text(
        "10/05/23, 14:00 - Mira: eski mesaj\n10/05/23, 14:01 - Ben: selam\n", encoding="utf-8")
    (box.life / "whatsapp" / "WhatsApp Chat with Deniz.txt").write_text(
        "10/05/23, 14:00 - Deniz: merhaba\n10/05/23, 14:01 - Ben: selam\n", encoding="utf-8")
    box.sync(message(1, "Mira", dm=True))
    assert box.aliases() == [[LID], ["export:Deniz"]]  # only the phone-free text export keeps export:<name>


def test_base64_placeholders_are_never_names(box):
    junk = "+AbC9/dEf0+gH=="
    assert clean_name(junk) is None and clean_name("+Mira=") is None
    assert clean_name("Mira") == "Mira" and clean_name("+90 532 000 11 22") == "+90 532 000 11 22"
    assert normalize_web_message(message(1, junk))["sender"] is None
    assert normalize_web_message(message(1, junk, dm=True))["chat"] == LID
    box.sync(message(1, junk), message(2, junk, jid=LID2, dm=True))
    names = [r[0] for r in box.rows("SELECT display_name FROM person UNION ALL SELECT name FROM person_alias")]
    assert not [n for n in names if junk in n]
    model = box.store().model()
    assert sorted(model.name.values()) == ["WhatsApp …0111", "WhatsApp …0222"]
    assert not model.candidates
    box.sync(message(3, "Mira"))
    assert box.store().model().aliases[("whatsapp", LID)].name == "Mira"


def _with_mail(box):
    with closing(sqlite3.connect(box.db)) as conn, conn:
        pid = conn.execute("INSERT INTO person (display_name) VALUES ('Mira D')").lastrowid
        conn.execute("INSERT INTO person_alias VALUES (?,?,?,'Mira D')", (pid, *MAIL))


def test_a_decision_made_on_the_old_export_name_still_applies(box):
    old = ("whatsapp", "export:Mira")
    box.decisions.add(MAIL, old, "same")
    box.sync(message(1, "Mira"))
    _with_mail(box)
    model = box.store().model()
    assert model.canon_of_key[MAIL] == model.canon_of_key[("whatsapp", LID)]
    assert ordered(MAIL, ("whatsapp", LID)) in model.effective
    history = box.store().matches("all")["history"]
    assert len(history) == 1 and history[0]["b"]["alias"] == LID
    # and still after the account's phone becomes known, in a database rebuilt from nothing
    box.sync(message(2, "Mira Deniz", phone="+905320001122"), rebuild=True)
    _with_mail(box)
    model = box.store().model()
    assert model.canon_of_key[MAIL] == model.canon_of_key[("whatsapp", PHONE)]


def test_a_namesake_with_a_phone_does_not_hide_where_the_old_name_went(box):
    box.decisions.add(MAIL, ("whatsapp", "export:Mira"), "different")
    box.sync(message(1, "Mira"), message(2, "Mira", jid=LID2, phone="+905320001122"))
    _with_mail(box)
    assert ordered(MAIL, ("whatsapp", LID)) in box.store().model().effective
    box.sync(message(3, "Mira", jid="3@lid"))  # two phone-less accounts share the name: the first answer stays
    assert box.rows("SELECT alias FROM alias_moved") == [(LID,)]


def test_an_undone_decision_on_the_old_name_is_not_asked_again(box):
    box.decisions.undo(box.decisions.add(MAIL, ("whatsapp", "export:Mira Deniz"), "same", actor="auto"))
    box.sync(message(1, "Mira Deniz"), message(2, "Mira Deniz", text="adresim mira.deniz@example.invalid"))
    with closing(sqlite3.connect(box.db)) as conn, conn:
        pid = conn.execute("INSERT INTO person (display_name) VALUES ('Mira')").lastrowid
        conn.execute("INSERT INTO person_alias VALUES (?,?,?,'Mira')", (pid, *MAIL))
    store = box.store()
    assert [c for c in store.model().candidates if {c.a, c.b} == {MAIL, ("whatsapp", LID)}]
    assert automatch.resolve(store) == []


def test_old_export_people_are_retired_when_the_account_is_known(box):
    box.sync()
    with closing(sqlite3.connect(box.db)) as conn, conn:  # what the previous importer left behind
        for name in ("Mira", "Eski Ad"):
            pid = conn.execute("INSERT INTO person (display_name) VALUES (?)", (name,)).lastrowid
            conn.execute("INSERT INTO person_alias VALUES (?,'whatsapp',?,?)", (pid, f"export:{name}", name))
    box.sync(message(1, "Mira"))
    assert box.aliases() == [[LID]]
    assert box.rows("SELECT count(*) FROM person") == [(1,)]
    assert box.rows("SELECT * FROM alias_moved") == [("whatsapp", "export:Mira", LID)]


def test_a_lid_is_not_read_as_a_phone_number(box):
    assert match.phone_digits("111000111222@lid") is None
    assert match.phone_digits(PHONE) == "905320001122"
    box.sync(message(1, "Mira", phone="+905320001122"))
    store = box.store()
    model = store.model()
    assert model.aliases[("whatsapp", LID)].spare and not model.aliases[("whatsapp", PHONE)].spare
    assert store.alias_view(model, ("whatsapp", LID))["shown"] == "…0111"


NODE = r"""
const fs = require("fs");
const stores = JSON.parse(process.argv[2]);
const request = (result, onOpen) => { const r = { result }; setTimeout(() => r.onsuccess && r.onsuccess({ target: r }), 0); return r; };
const cursor = (rows) => { const r = {}; let i = 0;
  const step = () => { r.result = i < rows.length ? { key: rows[i][0], value: rows[i][1], continue() { i++; setTimeout(step, 0); } } : null;
    r.onsuccess({ target: r }); };
  setTimeout(step, 0); return r; };
const names = Object.keys(stores); names.contains = (n) => names.includes(n);
const db = { objectStoreNames: names, close() {},
  transaction: () => ({ objectStore: (n) => ({ openCursor: () => cursor(stores[n]) }) }) };
globalThis.window = globalThis;
globalThis.indexedDB = { open: () => request(db) };
globalThis.require = () => ({ DbEncKeyStore: { getDbMsgEncKeys: () => [{ id: 1 }], getEncKeys: () => [] } });
const on = { addListener() {} };
globalThis.chrome = { runtime: { onInstalled: on, onStartup: on, onMessage: on }, alarms: { onAlarm: on } };
(0, eval)(fs.readFileSync(process.argv[1], "utf8") + ";globalThis.extract = extractMessagesInMainWorld;");
extract(0).then((out) => console.log(JSON.stringify(out)));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_extension_finds_the_phone_in_other_local_records_and_drops_junk_names():
    def msg(n, author):
        return [n, {"id": f"false_77@g.us_{n}_{author}", "t": T0 + n, "type": "chat", "body": f"m{n}", "author": author}]
    stores = {
        "chat": [["77@g.us", {"id": "77@g.us", "name": "+AbC9/dEf0+gH=="}]],
        "group-metadata": [["77@g.us", {"id": "77@g.us", "subject": "Ekip"}]],
        "contact": [
            ["1@lid", {"id": "1@lid", "name": "Ada", "phoneNumber": "905320000001@c.us"}],
            ["2@lid", {"id": "2@lid", "pushname": "+AbC9/dEf0+gH=="}],
            ["3@lid", {"id": "3@lid", "pushname": "Can"}],
            ["905320000003@c.us", {"id": "905320000003@c.us", "lid": {"_serialized": "3@lid"}}],
            ["4@lid", {"id": "4@lid", "pushname": "Ece"}],
        ],
        "lid-pn-mapping": [["2@lid", {"lid": "2@lid", "phoneNumber": "905320000002@c.us"}]],
        "message": [msg(n, f"{n}@lid") for n in (1, 2, 3, 4)],
    }
    script = Path(__file__).parents[1] / "extensions/whatsapp-web/background.js"
    run = subprocess.run(["node", "-e", NODE, str(script), json.dumps(stores)], capture_output=True, text=True, timeout=30)
    out = json.loads(run.stdout) if run.returncode == 0 and run.stdout else pytest.fail(run.stderr[-600:])
    rows = {m["sender_jid"]: normalize_web_message(m) for m in out["messages"]}
    assert {j: m["phone"] for j, m in rows.items()} == {
        "1@lid": "+905320000001", "2@lid": "+905320000002", "3@lid": "+905320000003", "4@lid": None}
    assert rows["2@lid"]["sender"] == "905320000002" and rows["3@lid"]["sender"] == "Can"
    assert {m["chat"] for m in rows.values()} == {"Ekip"}
