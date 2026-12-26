"""People tab: the automatic list, a person's page, and the Matches tab's move into it (every name and number is made up)."""
import datetime as dt
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from defter.site import match, people, record_search
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.timeline import db
from defter.timeline.ingest import Batch
from test_web import login, req, running_server

STATIC = Path(people.__file__).parent / "static"
TODAY = dt.date(2026, 12, 20)
ADA, ADA_WA = ("email", "ada.nehir@example.invalid"), ("whatsapp", "905000000001@s.whatsapp.net")
CAN = ("whatsapp", "905000000002@s.whatsapp.net")
SELIN = ("email", "selin.tepe@example.invalid")
SHOP = ("email", "merhaba@modaduragi.invalid")
NEWS = ("email", "bulten@haberci.invalid")
GROUP_ONLY = ("whatsapp", "905000000003@s.whatsapp.net")
NAMES = {ADA: "Ada Nehir", ADA_WA: "Ada N.", CAN: "Cansel Demirok", SELIN: "Selin Tepe", SHOP: "Moda Durağı",
         NEWS: "Haberci", GROUP_ONLY: "Tarık Ovalı"}


class World:
    """Messages, e-mails and filed records in a database that can be rebuilt; decisions and IDs stay."""

    def __init__(self, tmp):
        self.tmp, self.path, self.rows, self.names = tmp, tmp / "cfv.sqlite", [], dict(NAMES)

    def chat(self, who, days_ago, out=False, group=None):
        self.rows.append(("whatsapp", who, days_ago, out, group, None))

    def mail(self, who, days_ago, out=False):
        self.rows.append(("email", who, days_ago, out, None, None))

    def record(self, days_ago, title, body=""):
        self.rows.append(("brain_note", None, days_ago, False, title, body))

    def build(self, order=1):
        self.path.unlink(missing_ok=True)
        db.init_db(self.path)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            batch = Batch(conn, "test", self.tmp / "raw", "test")
            for key in list(self.names)[::order]:
                batch.person(key[1], self.names[key], key[0])
            for n, (kind, who, ago, out, text, body) in list(enumerate(self.rows))[::order]:
                start = dt.datetime.combine(TODAY - dt.timedelta(days=ago), dt.time(9, n % 60), dt.timezone.utc)
                if kind in ("linkedin", "instagram"):
                    payload = {"chat_jid": f"{kind}:{who[1]}", "chat_type": "group" if text else "dm", "from_me": out}
                elif kind == "whatsapp":
                    payload = {"chat_jid": f"{text}@g.us" if text else who[1], "chat_type": "group" if text else "dm",
                               "from_me": out}
                elif kind == "email":
                    payload = {"direction": "out" if out else "in"}
                else:
                    payload = {"topic": "test"}
                eid = batch.event(f"e{n}", kind, start, title=text, body=body, payload=payload)
                if who and not (kind == "whatsapp" and out):  # your own messages carry no sender
                    batch.link_person(eid, batch.person(who[1], self.names[who], who[0]), "recipient" if out else "sender")
        return self.pages()

    def pages(self):
        return people.Pages(Store(self.path, Decisions(self.tmp / "config" / "decisions.sqlite"), require_synthetic=False,
                                  life_dir=self.tmp / "life"))


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.chat(ADA_WA, 9), w.chat(ADA_WA, 8, out=True), w.chat(ADA_WA, 2)
    w.mail(ADA, 30), w.mail(ADA, 29, out=True)
    w.chat(CAN, 40), w.chat(CAN, 40, out=True)
    w.mail(SELIN, 200), w.mail(SELIN, 199, out=True)
    w.mail(SHOP, 3), w.mail(SHOP, 2, out=True)
    for ago in range(1, 20):
        w.mail(NEWS, ago)
        w.chat(GROUP_ONLY, ago, group="team")
    w.chat(GROUP_ONLY, 1, out=True, group="team")
    return w


def listed(pages, today=TODAY):
    return {p["name"]: p for p in pages.list(today.isoformat())["people"]}


def uid(pages, key):
    return pages.store.model().canon_of_key[key]


def test_the_list_holds_recent_two_way_contacts_only(world):
    found = listed(world.build())
    # the shop and the newsletter wrote, the colleague only shares a group, Selin's mails are too old
    assert set(found) == {"Ada Nehir", "Ada N.", "Cansel Demirok"}
    assert list(found)[-1] == "Cansel Demirok"  # the freshest contact comes first
    last = found["Ada N."]["last"]
    assert (last["channel"], last["direction"], last["day"]) == ("whatsapp", "in", "2026-12-18")


@pytest.mark.parametrize("channel", ["linkedin", "instagram"])
def test_a_direct_chat_on_another_network_counts_as_contact(world, channel):
    friend, crowd = (channel, f"{channel}:mert-kaya"), (channel, f"{channel}:ece-duran")
    world.names |= {friend: "Mert Kayalar", crowd: "Ece Duranlar"}
    world.rows += [(channel, friend, 5, False, None, "hi"), (channel, friend, 1, True, None, "hello"),
                   (channel, crowd, 1, False, "team", "hi"), (channel, crowd, 1, True, "team", "hello")]
    found = listed(world.build())
    assert "Ece Duranlar" not in found  # only shares a group
    last = found["Mert Kayalar"]["last"]
    assert (last["channel"], last["direction"], last["day"]) == (channel, "out", "2026-12-19")


def test_companies_and_lists_are_left_out_even_when_you_answered_them(world):
    for key, name in {("email", "ebru@modaduragi.invalid"): "Ebru Moda Durağı", ("email", "info@kulup.invalid"): "Kulüp",
                      ("email", "x@mcsv.invalid"): "Deri Ltd Şti", ("whatsapp", "905000000009@s.whatsapp.net"): "Kargo Destek"}.items():
        world.names[key] = name
        (world.mail if key[0] == "email" else world.chat)(key, 2)
        (world.mail if key[0] == "email" else world.chat)(key, 1, out=True)
    assert set(listed(world.build())) == {"Ada Nehir", "Ada N.", "Cansel Demirok"}


def test_the_list_stops_at_the_limit(world, monkeypatch):
    monkeypatch.setattr(people, "LIMIT", 2)
    assert len(listed(world.build())) == 2


def test_a_mention_brings_someone_back_and_opens_its_record(world):
    world.record(3, "Lunch plan", "Met Selin Tepe about the boat.")
    world.record(2, "Trip", "Selin'le konuşuldu, tekne tamam.")
    world.record(1, "Not her", "The word selin in lower case is a flood.")
    pages = world.build()
    assert listed(pages)["Selin Tepe"]["mentions"] == 2
    page = pages.person(uid(pages, SELIN), TODAY.isoformat())
    assert [r["title"] for r in page["records"]] == ["Trip", "Lunch plan"] and page["records_total"] == 2
    assert (page["last"]["channel"], page["last"]["direction"]) == ("email", "out")
    with closing(pages.store.conn()) as conn:
        for item in [*page["records"], page["last"]]:
            assert record_search.read(conn, item["event"], item["key"], "", None)["day"] == item["day"]


def test_a_first_name_two_people_share_is_not_a_mention(world):
    other = ("email", "selin.kara@example.invalid")
    world.names[other] = "Selin Kara"
    world.mail(other, 5), world.mail(other, 4, out=True)
    world.record(3, "Someone", "Selin called.")
    world.record(2, "Clear", "Selin Kara called.")
    pages = world.build()
    assert pages.person(uid(pages, SELIN), TODAY.isoformat())["records"] == []
    assert [r["title"] for r in pages.person(uid(pages, other), TODAY.isoformat())["records"]] == ["Clear"]


def test_the_link_opens_the_same_person_after_a_rebuild_and_a_merge(world):
    pages = world.build()
    mail, chat = uid(pages, ADA), uid(pages, ADA_WA)
    assert mail != chat
    pages = world.build(order=-1)
    assert pages.person(mail)["name"] == "Ada Nehir" and pages.person(chat)["name"] == "Ada N."
    decision = pages.store.decide(ADA, ADA_WA, "same")
    joined = pages.person(mail, TODAY.isoformat())
    assert joined == pages.person(chat, TODAY.isoformat()) and joined["last"]["channel"] == "whatsapp"
    assert "Ada N." not in listed(pages)  # one row now
    pages = world.build()
    assert pages.person(mail)["id"] == pages.person(chat)["id"] == joined["id"]
    pages.store.decisions.undo(decision)
    assert (pages.person(mail)["name"], pages.person(chat)["name"]) == ("Ada Nehir", "Ada N.")
    assert pages.person("k000000000000") is None


def test_the_list_is_worked_out_once_per_day_and_database(world, monkeypatch):
    made = []
    real = people.Directory
    monkeypatch.setattr(people, "Directory", lambda *a: made.append(1) or real(*a))
    pages = world.build()
    pages.list("2026-12-20"), pages.list("2026-12-20"), pages.person(uid(pages, ADA), "2026-12-20")
    assert len(made) == 1
    pages.list("2026-12-21")
    pages.store.decide(ADA, CAN, "different")
    pages.list("2026-12-21")
    assert len(made) == 3


def test_people_api_needs_a_session_and_follows_the_id(world, tmp_path):
    world.build()
    store = world.pages().store
    with running_server(store, tmp_path) as port:
        who = store.model().canon_of_key[CAN]
        for path in ("/api/people", f"/api/people/{who}", "/static/people.js"):
            r, body = req(port, "GET", path)
            assert r.status == 401 and len(body) < 40, path
        cookie = {"Cookie": login(port)[0].getheader("Set-Cookie").split(";", 1)[0]}
        r, body = req(port, "GET", "/api/people", headers=cookie)
        assert r.status == 200 and set(json.loads(body)) == {"today", "people"}
        r, body = req(port, "GET", f"/api/people/{who}", headers=cookie)
        assert r.status == 200 and json.loads(body)["name"] == "Cansel Demirok"
        assert req(port, "GET", "/api/people/k000000000000", headers=cookie)[0].status == 404
        assert req(port, "GET", "/api/people/12", headers=cookie)[0].status == 404
        r, _ = req(port, "GET", "/static/people.js", headers=cookie)
        assert r.status == 200 and r.getheader("Content-Type").startswith("text/javascript")


def test_matches_left_the_sidebar_and_the_old_link_still_has_a_target():
    html, app, page = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "people.js"))
    tabs = re.findall(r'data-tab="(\w+)"', html)
    assert "mx" not in tabs and "people" in tabs
    button = html[html.index('data-tab="people"'):]
    assert 'id="badge"' in button[:button.index("</button>")]  # the pending count moved with it
    section = html[html.index('<section id="people"'):]
    assert section.index('id="people-list"') < section.index('id="mx"') < section.index('id="mx-list"')
    assert "hash === '#mx' || PEOPLE_HASH.test(hash)) return 'people'" in app
    assert "matchCard" not in app and "/api/matches" in page
    assert ' style="' not in page


def test_every_people_string_exists_in_both_languages():
    html, page, i18n = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "people.js", "i18n.js"))
    keys = set(re.findall(r"""['"]((?:people|match|mx|career)\.[a-z_.]+[a-z_])['"]""", page))
    keys |= set(re.findall(r'data-i18n[a-z-]*="((?:nav|people|mx)\.[a-z_.]+)"', html))
    keys |= {f"match.m.{m}" for m in [*match.METHOD_LABEL, "manual"]}
    keys |= {f"match.seg.{s}" for s in ("pending", "auto", "dismissed", "same", "different", "all")}
    keys |= {f"match.st.{s}" for s in ("pending", "auto", "dismissed", "same", "different", "blocked")}
    keys |= {f"src.{s}" for s in ("contacts", "phone", "whatsapp", "iphone-photos", "email")}
    assert len(keys) > 60
    for key in keys:
        assert i18n.count(f"'{key}':") == 2, key
