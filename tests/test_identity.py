"""Permanent person IDs, co-occurrence evidence and near-name suggestions (every name and number is made up)."""
import datetime as dt
import sqlite3
from contextlib import closing

import pytest

from defter.site import automatch, evidence, identity, match, names
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.timeline import db
from defter.timeline.ingest import Batch

ADA = ("email", "ada@example.invalid")
ADA_WA = ("whatsapp", "905000000001@s.whatsapp.net")
CAN = ("email", "can@example.invalid")
CAN_WA = ("whatsapp", "905000000002@s.whatsapp.net")
T0 = dt.datetime(2026, 11, 1, 9, tzinfo=dt.timezone.utc)


class World:
    """A database that can be thrown away and built again; the config folder stays, as in real life."""

    def __init__(self, tmp):
        self.path, self.tmp, self.n = tmp / "cfv.sqlite", tmp, 0
        self.config = tmp / "config"

    def build(self, people, *, order=1, events=()):
        self.path.unlink(missing_ok=True)
        db.init_db(self.path)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            batch = Batch(conn, "test", self.tmp / "raw", "test")
            for key, name in list(people)[::order]:
                batch.person(key[1], name, key[0])
            for days, kind, title, keys in events:
                self.n += 1
                jid = f"{title}@g.us" if kind == "whatsapp" else None
                eid = batch.event(f"e{self.n}", kind, T0 + dt.timedelta(days=days), title=title,
                                  payload={"chat_jid": jid, "chat_type": "group"} if jid else {"direction": "out"})
                for key in keys:
                    batch.link_person(eid, batch.person(key[1], key[1], key[0]), "sender")
        return self.store()

    def store(self):
        return Store(self.path, Decisions(self.config / "decisions.sqlite"), require_synthetic=False,
                     life_dir=self.tmp / "life")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


PEOPLE = [(ADA, "Ada Nehir"), (ADA_WA, "Ada"), (CAN, "Can Demirok"), (CAN_WA, "Deniz")]


def uid(store, key):
    return store.model().canon_of_key[key]


def test_ids_survive_a_full_rebuild_in_another_order(world):
    before = world.build(PEOPLE)
    ids = {k: uid(before, k) for k, _ in PEOPLE}
    assert len(set(ids.values())) == 4 and all(identity.UID.match(u) for u in ids.values())
    with closing(sqlite3.connect(world.path)) as conn:
        old = dict(conn.execute("SELECT alias, person_id FROM person_alias"))
    after = world.build(PEOPLE, order=-1)
    with closing(sqlite3.connect(world.path)) as conn:
        assert dict(conn.execute("SELECT alias, person_id FROM person_alias")) != old  # the row numbers did move
    assert {k: uid(after, k) for k, _ in PEOPLE} == ids
    assert after.person(ids[ADA])["name"] == "Ada Nehir"


def test_a_merged_id_redirects_and_comes_back_when_the_merge_is_undone(world):
    store = world.build(PEOPLE)
    a, b = uid(store, ADA), uid(store, ADA_WA)
    decision = store.decide(ADA, ADA_WA, "same")
    keep = uid(store, ADA)
    assert keep in (a, b) and uid(store, ADA_WA) == keep
    for link in (a, b):  # both old links open the joined person, on its page and as a pinned strip
        assert store.person(link)["id"] == keep
        assert store.person_strip(link, "2026-11-01", "2026-11-30")["id"] == keep
    rebuilt = world.build(PEOPLE, order=-1)
    assert rebuilt.person(a)["id"] == rebuilt.person(b)["id"] == keep
    rebuilt.decisions.undo(decision)
    assert (uid(rebuilt, ADA), uid(rebuilt, ADA_WA)) == (a, b)
    assert rebuilt.person(a)["id"] == a and rebuilt.person(b)["id"] == b


def test_chained_merges_still_resolve(world):
    store = world.build(PEOPLE)
    old = {k: uid(store, k) for k, _ in PEOPLE}
    store.decide(CAN, CAN_WA, "same")
    store.model()
    store.decide(ADA, ADA_WA, "same")
    store.model()
    store.link_people(old[ADA_WA], old[CAN_WA])  # old IDs are accepted here too
    assert len({store.person(u)["id"] for u in old.values()}) == 1
    with pytest.raises(KeyError):
        store.link_people(old[ADA], old[CAN])  # already one person


def test_a_split_leaves_the_id_with_its_founder(world):
    store = world.build(PEOPLE)
    a = uid(store, ADA)
    late = ("whatsapp", "905000000003@s.whatsapp.net")
    store.decide(ADA, late, "same") if late in store.model().aliases else store.decisions.add(ADA, late, "same")
    store = world.build([*PEOPLE, (late, "A")])  # arrives already joined, so it never had an ID of its own
    assert uid(store, late) == a
    store.decide(ADA, late, "different")
    assert uid(store, ADA) == a and uid(store, late) != a
    split = uid(store, late)
    assert uid(world.build([(late, "A"), *PEOPLE]), late) == split


def test_an_id_waits_for_a_person_who_is_missing_from_one_build(world):
    a = uid(world.build(PEOPLE), ADA)
    without = world.build(PEOPLE[1:])
    assert without.person(a) is None and without.person("k000000000000") is None
    assert uid(world.build(PEOPLE), ADA) == a


def test_an_alias_that_moved_brings_its_id_and_its_decisions(world):
    old, new = ("whatsapp", "export:Ada"), ("whatsapp", "777@lid")
    store = world.build([(old, "Ada"), (CAN, "Can Demirok")])
    before = uid(store, old)
    store.decide(old, CAN, "same")
    joined = uid(store, old)
    store = world.build([(new, "Ada"), (CAN, "Can Demirok")])
    with closing(sqlite3.connect(world.path)) as conn, conn:
        conn.execute("CREATE TABLE alias_moved (source_kind TEXT, old_alias TEXT, alias TEXT)")
        conn.execute("INSERT INTO alias_moved VALUES (?,?,?)", (*old, new[1]))
    assert uid(store, new) == uid(store, CAN) == joined
    assert store.person(before)["id"] == joined
    # a later rebuild has no trace of the old name any more: the ID still knows whose decision it was
    store = world.build([(new, "Ada"), (CAN, "Can Demirok")])
    assert store.model().effective and uid(store, new) == uid(store, CAN) == joined


def test_an_old_name_joins_an_account_that_already_had_an_id(world):
    old, new = ("whatsapp", "export:Ada"), ("whatsapp", "777@lid")
    store = world.build([(old, "Ada"), (new, "Ada N"), (CAN, "Can Demirok")])
    was, account = uid(store, old), uid(store, new)
    store.decide(old, CAN, "different")
    store = world.build([(new, "Ada N"), (CAN, "Can Demirok")])
    with closing(sqlite3.connect(world.path)) as conn, conn:
        conn.execute("CREATE TABLE alias_moved (source_kind TEXT, old_alias TEXT, alias TEXT)")
        conn.execute("INSERT INTO alias_moved VALUES (?,?,?)", (*old, new[1]))
    assert uid(store, new) == store.person(was)["id"] == account
    store = world.build([(new, "Ada N"), (CAN, "Can Demirok")])
    assert store.person(was)["id"] == account
    assert [d["verdict"] for d in store.model().effective.values()] == ["different"]


def test_two_processes_agree_and_reading_does_not_rewrite_the_file(world):
    first = world.build(PEOPLE)
    ids = [uid(first, k) for k, _ in PEOPLE]
    path = first.people.path
    assert path == world.config / "people.sqlite" and path.stat().st_mode & 0o777 == 0o600
    before = path.read_bytes()
    assert [uid(world.store(), k) for k, _ in PEOPLE] == ids
    assert path.read_bytes() == before


def test_a_file_that_cannot_be_opened_does_not_stop_the_site(world):
    world.config.mkdir()
    (world.config / "people.sqlite").write_bytes(b"not a database, just text" * 100)
    store = world.build(PEOPLE)
    assert store.person(uid(store, ADA))["name"] == "Ada Nehir" and not store.people.saved


# ------------------------------------------------------------------ names
def test_tags_are_stripped_and_initials_are_not():
    assert names.split_tag("Ada Nehir İTÜ") == ("Ada Nehir", "İTÜ")
    assert names.split_tag("Ada TPM") == ("Ada", "TPM")
    assert names.split_tag("Ada Nehir B") == ("Ada Nehir", "B")
    for name in ("Ada N", "Ada N.", "ADA NEHİR CAN", "Ada", "Ada Can", "Ada Nehir 12"):
        assert names.split_tag(name) == (name, None)
    assert names.tag_clash("Ada İTÜ", "Ada ODT") and not names.tag_clash("Ada İTÜ", "Ada")


def test_jaro_winkler_and_token_set():
    assert names.jaro_winkler("martha", "marhta") == pytest.approx(0.961, abs=1e-3)
    assert names.jaro_winkler("dixon", "dicksonx") == pytest.approx(0.813, abs=1e-3)
    assert names.jaro_winkler("abc", "xyz") == 0.0 and names.jaro_winkler("ada", "ada") == 1.0
    assert names.token_set(["ada", "nehir"], ["ada", "su", "nehir"]) == 1.0
    assert names.similar(["ada", "cercioglu"], ["ada", "cerciolgu"])[0] == "name_fuzzy"
    assert names.similar(["ada", "nehir"], ["ada", "su", "nehir"])[0] == "name_partial"
    assert names.similar(["ada", "kaya"], ["ada", "kara"]) is None  # two real surnames
    assert names.similar(["ada"], ["adaa"]) is None


def test_near_names_are_suggested_but_never_merged(world):
    people = [(ADA, "Ada Çerçioğlu"), (ADA_WA, "Ada Çerçiolğu"), (CAN, "Can Su Demirok"), (CAN_WA, "Can Demirok"),
              (("email", "ece@example.invalid"), "Ece Baran"), (("whatsapp", "905000000009@s.whatsapp.net"), "Ece Baran İTÜ")]
    store = world.build(people)
    model = store.model()
    found = {c.method: c for c in model.candidates}
    assert {m for m in found if m.startswith("name_")} == {"name_fuzzy", "name_partial", "name_tag"}
    assert all(c.confidence < match.AUTO_MIN and model.status[(c.a, c.b)] == "pending" for c in found.values())
    # the strict rules still decide only what they decided before: a typo is not a "different surname"
    assert automatch.resolve(store) == []


def test_clashing_tags_lower_the_confidence(world):
    store = world.build([(ADA, "Ada İTÜ"), (ADA_WA, "Ada ODT"), (CAN, "Can İTÜ"), (CAN_WA, "Can")])
    cards = {c["a"]["name"].split()[0]: c for c in store.matches("pending")["items"]}
    assert "Ada" not in cards or cards["Ada"]["evidence"]["tag_clash"]
    assert cards["Can"]["evidence"]["tag_clash"] is False
    model = store.model()
    a, b = model.aliases[ADA], model.aliases[ADA_WA]
    c = match.Candidate(ADA, ADA_WA, "first_name", 0.45)
    model.candidates, model.status = [c], {(ADA, ADA_WA): "pending"}
    with closing(store.conn()) as conn:
        evidence.apply(model, conn)
    assert (a.name, b.name) == ("Ada İTÜ", "Ada ODT") and c.confidence == pytest.approx(0.25)


# ------------------------------------------------------------------ evidence
FRIENDS = [("email", f"f{n}@example.invalid") for n in range(12)]


def test_shared_groups_contacts_and_days_are_counted_and_lift_the_queue(world):
    export = ("whatsapp", "export:Ada")
    people = [(ADA, "Ada Nehir"), (ADA_WA, "Ada"), (export, "Ada N"), (CAN, "Can Demirok"), (CAN_WA, "Can"),
              *((f, f"Kisi {'abcdefghijkl'[n]}") for n, f in enumerate(FRIENDS))]
    events = [(0, "whatsapp", "Kampçılar", [ADA_WA]), (1, "whatsapp", "Kampçılar", [export])]
    events += [(d, "email", "x", [ADA]) for d in (3, 40, 80)] + [(d, "whatsapp", "Baska", [ADA_WA]) for d in (3, 40, 80)]
    events += [(100, "calendar", "yemek", [ADA, FRIENDS[0]]), (101, "calendar", "yemek", [ADA_WA, FRIENDS[0]])]
    # a crowd says nothing: twelve people and both sides at one event
    events += [(102, "calendar", "konser", [ADA, ADA_WA, CAN, CAN_WA, *FRIENDS])]
    store = world.build(people, events=events)
    store.decide(ADA, export, "same")
    cards = store.matches("pending")["items"]
    ada = next(c for c in cards if {c["a"]["alias"], c["b"]["alias"]} == {ADA[1], ADA_WA[1]})
    can = next(c for c in cards if {c["a"]["alias"], c["b"]["alias"]} == {CAN[1], CAN_WA[1]})
    together = ada["evidence"]["together"]
    assert (together["groups"], together["days"], together["contacts"]) == (1, 3, 1)
    assert together["names"] == {"groups": ["Kampçılar"], "contacts": ["Kisi a"]}
    assert ada["confidence"] > ada["evidence"]["base"] and ada["confidence"] < match.AUTO_MIN
    assert (can["evidence"]["together"]["groups"], can["evidence"]["together"]["contacts"]) == (0, 0)
    assert can["confidence"] == can["evidence"]["base"]
    assert cards.index(ada) < cards.index(can)  # more records and more evidence: first in the queue


def test_two_accounts_in_one_group_are_not_evidence_for_one_person(world):
    other = ("whatsapp", "888@lid")
    store = world.build([(ADA, "Ada Nehir"), (ADA_WA, "Ada"), (other, "Ada Nehir")],
                        events=[(0, "whatsapp", "Kampçılar", [ADA_WA]), (1, "whatsapp", "Kampçılar", [other])])
    model = store.model()  # the mail and the @lid account share a full name and are joined
    assert model.canon_of_key[ADA] == model.canon_of_key[other]
    card = next(c for c in store.matches("pending")["items"] if ADA_WA[1] in (c["a"]["alias"], c["b"]["alias"]))
    assert card["evidence"]["together"]["groups"] == 1
    assert card["confidence"] == card["evidence"]["base"]


def test_evidence_never_reaches_the_automatic_threshold():
    ev = evidence.Evidence.__new__(evidence.Evidence)
    ev._account = lambda _: set()
    strong = {"groups": 9, "contacts": 9, "days": 99, "expected_days": 1.0}
    for confidence in (0.05, 0.45, 0.8, 0.88):
        assert confidence < ev.lift(confidence, strong, "a", "b") < match.AUTO_MIN
    assert ev.lift(0.92, strong, "a", "b") == 0.92
