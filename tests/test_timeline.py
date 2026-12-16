"""Core timeline, ICS calendar, Turkish FTS search, and Gmail reader tests (synthetic data)."""

import datetime as dt
import json
from pathlib import Path

import pytest

from defter.timeline import db, search
from defter.timeline.ingest import Batch
from defter.timeline.sources import calendar_ics, gmail

FIX = Path(__file__).parent / "fixtures"


def test_fts_query_turkish():
    assert search.fts_query("Işık İzmir") == '"Işik"* "izmir"*'
    assert search.fts_query('"robot kol" ders') == '"robot kol" "ders"*'


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("CFV_DATA", str(tmp_path / "data"))
    return db.connect(db.init_db(tmp_path / "t.sqlite"))


def test_calendar_ics_recurrence_and_all_day(conn):
    stats = calendar_ics.ingest(conn, [FIX / "sample.ics"])
    assert stats["events"] == 5
    rows = conn.execute("SELECT local_date, title, time_quality FROM event ORDER BY start_utc").fetchall()
    assert [r[0] for r in rows if r[1] == "Robotik dersi"] == ["2025-03-03", "2025-03-10", "2025-03-17"]
    assert ("2025-03-15", "Yarışma günü", "day") in rows
    hits = search.search(conn, "dis hekim")
    assert hits and hits[0]["title"] == "Diş hekimi"


def test_reingest_replaces_events(conn):
    calendar_ics.ingest(conn, [FIX / "sample.ics"])
    calendar_ics.ingest(conn, [FIX / "sample.ics"])
    assert conn.execute("SELECT count(*) FROM event").fetchone()[0] == 5


def test_whatsapp_title_not_indexed(conn, tmp_path):
    b = Batch(conn, "test", tmp_path / "x", "test")
    t = dt.datetime(2025, 9, 30, 10, 0, tzinfo=dt.timezone.utc)
    b.event("m1", "whatsapp", t, title="Örnek Grup", body="👍", payload={"sender": "ben"})
    b.event("m2", "whatsapp", t, title="Örnek Grup", body="robot geldi", payload={"sender": "ben"})
    b.event("t1", "todo", t, title="robot topla", payload={"done": True, "order": 1})
    assert {h["body"] if "body" in h else h["snippet"] for h in search.search(conn, "robot")} \
        == {"robot geldi", "robot topla"}
    (w,) = search.weeks(conn, "robot")
    assert w["week"] == "2025-W40" and w["hits"] == 2


def test_turkish_search_end_to_end(conn, tmp_path):
    b = Batch(conn, "test", tmp_path / "y", "test")
    b.event("n1", "note", dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc), title="IŞIK sensörü", body="ölçüm")
    for q in ("ışık", "IŞIK", "isik", "Işık sens", "olcum"):
        assert len(search.search(conn, q)) == 1, q


def test_gmail_reader(conn, tmp_path):
    acc = tmp_path / "me@example.com"
    acc.mkdir()
    msgs = [
        {"id": "g1", "thread": "t1", "time": "2025-04-01T09:00:00Z", "labels": ["INBOX", "CATEGORY_UPDATES"],
         "from": "Ayşe Örnek <ayse@example.com>", "to": "me@example.com", "cc": None,
         "subject": "Robot toplantısı", "snippet": "yarın atölyede"},
        {"id": "g2", "thread": "t1", "time": "2025-04-01T10:00:00Z", "labels": ["SENT"],
         "from": "Ben <me@example.com>", "to": "ayse@example.com", "cc": "Can <can@example.com>",
         "subject": "Re: Robot toplantısı", "snippet": "tamam"},
        {"id": "g3", "thread": "t2", "time": "2025-04-02T10:00:00Z", "labels": ["SPAM"],
         "from": "x@example.com", "to": "me@example.com", "subject": "kazandınız", "snippet": "..."},
    ]
    (acc / "messages.jsonl").write_text("".join(json.dumps(m) + "\n" for m in msgs))
    assert gmail.ingest(conn, tmp_path) == {"emails": 2, "skipped": 1}
    rows = conn.execute("SELECT external_id, kind, title, body, json_extract(payload,'$.direction') "
                        "FROM event ORDER BY start_utc").fetchall()
    assert [r[:3] for r in rows] == [("g1", "email", "Robot toplantısı"), ("g2", "email", "Re: Robot toplantısı")]
    assert rows[0][3] == "Kimden: Ayşe Örnek <ayse@example.com>\nKime: me@example.com\nyarın atölyede"
    assert [r[4] for r in rows] == ["in", "out"]
    links = conn.execute("SELECT e.external_id, pa.alias, p.display_name, ep.role FROM event_person ep "
                         "JOIN event e ON e.id=ep.event_id JOIN person p ON p.id=ep.person_id "
                         "JOIN person_alias pa ON pa.person_id=p.id ORDER BY 1, 2").fetchall()
    assert links == [("g1", "ayse@example.com", "Ayşe Örnek", "sender"),
                     ("g2", "ayse@example.com", "Ayşe Örnek", "recipient"),
                     ("g2", "can@example.com", "Can", "recipient")]
    assert search.search(conn, "atolyede")[0]["title"] == "Robot toplantısı"
