"""Calendar availability, access role and suggested semester bands (all calendars made up)."""

import datetime as dt
import json
from contextlib import closing

import pytest

from defter.site import calendar_signals
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.timeline import db
from defter.timeline.ingest import Batch
from defter.timeline.sources import calendar_ics

COURSES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//made up//EN
X-WR-CALNAME:Courses
BEGIN:VEVENT
UID:algebra
DTSTART;TZID=Europe/Istanbul:20250922T100000
DTEND;TZID=Europe/Istanbul:20250922T120000
RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20251231T000000Z
TRANSP:OPAQUE
SUMMARY:Imaginary Algebra
END:VEVENT
BEGIN:VEVENT
UID:history
DTSTART;TZID=Europe/Istanbul:20250925T140000
DTEND;TZID=Europe/Istanbul:20250925T160000
RRULE:FREQ=WEEKLY;COUNT=14
SUMMARY:Invented History
END:VEVENT
BEGIN:VEVENT
UID:fair
DTSTART;VALUE=DATE:20251006
DTEND;VALUE=DATE:20251011
TRANSP:TRANSPARENT
SUMMARY:Harbour fair
END:VEVENT
END:VCALENDAR
"""
FIXTURES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//made up//EN
X-WR-CALNAME:Team fixtures
BEGIN:VEVENT
UID:match
DTSTART:20251007T170000Z
DTEND:20251007T190000Z
SUMMARY:Lighthouse United match
END:VEVENT
END:VCALENDAR
"""


def rows(title, start, weeks, step=7, **payload):
    first = dt.date.fromisoformat(start)
    return [(title, (first + dt.timedelta(days=step * i)).isoformat(), False, payload) for i in range(weeks)]


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "calendar"
    path.mkdir()
    (path / "Courses.ics").write_text(COURSES, encoding="utf-8")
    (path / "fixtures.ics").write_text(FIXTURES, encoding="utf-8")
    return path


def payloads(folder, tmp_path):
    with closing(db.connect(db.init_db(tmp_path / "t.sqlite"))) as conn, conn:
        calendar_ics.ingest(conn, sorted(folder.glob("*.ics")))
        return {title: json.loads(raw) for title, raw in conn.execute("SELECT title, payload FROM event")}


def test_ics_transparency_is_stored_and_the_role_stays_unknown(folder, tmp_path):
    got = payloads(folder, tmp_path)
    assert got["Imaginary Algebra"]["transparency"] == "opaque"
    assert got["Harbour fair"]["transparency"] == "transparent"
    assert got["Invented History"]["transparency"] == "opaque"  # no TRANSP line: busy by RFC 5545
    assert {p["access_role"] for p in got.values()} == {None}


@pytest.mark.parametrize("roles", [
    {"Courses": "owner", "fixtures": "reader"},
    {"kind": "calendar#calendarList", "items": [
        {"id": "me@example.invalid", "summary": "Courses", "accessRole": "owner"},
        {"id": "abc@example.invalid", "summary": "Team fixtures", "accessRole": "reader"}]},
])
def test_access_role_comes_from_calendars_json(folder, tmp_path, roles):
    (folder / "calendars.json").write_text(json.dumps(roles), encoding="utf-8")
    got = payloads(folder, tmp_path)
    assert got["Imaginary Algebra"]["access_role"] == "owner"
    assert got["Lighthouse United match"]["access_role"] == "reader"


def test_availability():
    assert calendar_signals.availability({}) == "busy"
    assert calendar_signals.availability({"transparency": "opaque", "access_role": "writer"}) == "busy"
    assert calendar_signals.availability({"transparency": "transparent"}) == "free"
    assert calendar_signals.availability({"transparency": "opaque", "access_role": "freeBusyReader"}) == "readonly"


@pytest.mark.parametrize("weeks, found", [(3, 0), (4, 1), (18, 1), (19, 0)])
def test_series_length_limits(weeks, found):
    assert len(calendar_signals.weekly_series(rows("Course", "2025-09-22", weeks))) == found


def test_series_rules():
    find = calendar_signals.weekly_series
    assert find(rows("Course", "2025-09-22", 7, step=14))[0]["count"] == 7  # every second week
    assert not find(rows("Course", "2025-09-22", 6, step=21))  # every third week is not a course
    assert not find(rows("Long walk", "2025-09-27", 14))  # Saturday
    assert not find(rows("Course", "2025-09-22", 14, transparency="transparent"))
    assert not find(rows("Course", "2025-09-22", 14, status="CANCELLED"))
    assert not find([(t, d, True, p) for t, d, _, p in rows("Course", "2025-09-22", 14)])
    # The same course next term is a second run, and spelling differences in case and Turkish i do not split one.
    both = find(rows("Isı dersi", "2025-09-22", 14) + rows("ISI DERSİ", "2026-02-16", 14))
    assert [(s["start"].isoformat(), s["count"]) for s in both] == [("2025-09-22", 14), ("2026-02-16", 14)]
    # Two skipped weeks (a holiday) stay inside one run.
    skipped = [r for i, r in enumerate(rows("Course", "2025-09-22", 14)) if i not in (5, 6)]
    assert [s["count"] for s in find(skipped)] == [12]


def test_overlapping_courses_become_one_semester():
    found = calendar_signals.semesters(
        rows("Algebra", "2025-09-22", 14) + rows("Algebra", "2025-09-24", 14) + rows("History", "2025-10-02", 12)
        + rows("Optics", "2026-02-16", 14) + rows("Sailing", "2026-06-22", 6))
    assert [(s["term"], s["year"], s["titles"]) for s in found] == [
        ("fall", 2025, ["Algebra", "History"]), ("spring", 2026, ["Optics"]), ("summer", 2026, ["Sailing"])]
    assert (found[0]["start"], found[0]["end"], found[0]["meetings"]) == ("2025-09-22", "2025-12-24", 40)


def build(tmp_path, folder, extra=None):
    path = db.init_db(tmp_path / "site.sqlite")
    with closing(db.connect(path)) as conn, conn:
        calendar_ics.ingest(conn, sorted(folder.glob("*.ics")))
        if extra:
            extra(conn)
    return Store(path, Decisions(tmp_path / "d.sqlite"), require_synthetic=False, life_dir=tmp_path / "life")


def test_window_suggests_the_semester_after_curated_and_repo_eras(folder, tmp_path):
    def extra(conn):
        batch = Batch(conn, "brain-milestones", tmp_path / "m.yaml", "test")
        batch.event("e1", "era", dt.datetime(2025, 11, 1, tzinfo=dt.timezone.utc), title="Harbour pilot",
                    time_quality="day", payload={"era_id": "harbour", "end_date": "2025-12-01", "category": "work"})
        code = Batch(conn, "github", tmp_path / "commits.jsonl", "test")
        for i in range(20):
            code.event(f"c{i}", "commit", dt.datetime(2025, 12, 1 + i, 9, tzinfo=dt.timezone.utc), title="work",
                       payload={"repo": "someone/lighthouse"})
    eras = build(tmp_path, folder, extra).window("2025-09-01", "2026-01-31")["eras"]
    assert [e["source"] for e in eras] == ["curated", "repo", "calendar"]
    band = eras[-1]
    assert band["suggested"] and band["titles"] == ["Imaginary Algebra", "Invented History"]
    assert (band["start"], band["end"], band["term"], band["year"]) == ("2025-09-22", "2025-12-29", "fall", 2025)
    assert not any(e["source"] == "calendar" for e in build(tmp_path, folder).window("2026-02-01", "2026-05-01")["eras"])


def test_a_curated_era_for_the_same_term_replaces_the_suggestion(folder, tmp_path):
    def extra(conn):
        batch = Batch(conn, "brain-milestones", tmp_path / "m.yaml", "test")
        batch.event("e1", "era", dt.datetime(2025, 9, 15, tzinfo=dt.timezone.utc), title="Autumn term",
                    time_quality="day", payload={"era_id": "autumn", "end_date": "2026-01-10"})
    eras = build(tmp_path, folder, extra).window("2025-09-01", "2026-01-31")["eras"]
    assert [e["title"] for e in eras] == ["Autumn term"]


def test_free_and_read_only_entries_do_not_inflate_scores(folder, tmp_path):
    (folder / "calendars.json").write_text('{"Team fixtures": "reader"}', encoding="utf-8")

    def extra(conn):
        batch = Batch(conn, "contacts", tmp_path / "c.vcf", "test")
        for title, name in (("Lighthouse United match", "Match Person"), ("Harbour fair", "Fair Person"),
                            ("Imaginary Algebra", "Class Person")):
            person = batch.person(f"{name}@example.invalid", name)
            for eid, in conn.execute("SELECT id FROM event WHERE title = ?", (title,)).fetchall():
                batch.link_person(eid, person, "attendee")
    store = build(tmp_path, folder, extra)

    window = store.window("2025-10-01", "2025-10-31")
    score = {n["label"]: (n["avail"], n["w"]) for n in window["nodes"] if n["type"] == "calendar"}
    assert score["Lighthouse United match"] == ("readonly", 0.1)
    assert score["Harbour fair"] == ("free", 0.5)  # five all-day days would have scored 41 when busy
    assert score["Imaginary Algebra"][0] == "busy" and score["Imaginary Algebra"][1] == 3
    assert [n["label"] for n in window["nodes"] if n["type"] == "person"] == ["Class Person"]

    # The heat lane counts busy entries only; the lane still starts at its first entry of any sort.
    days = {b["d"]: b.get("calendar", 0) for b in store.density("2025-10-06", "2025-10-08")["buckets"]}
    assert days == {"2025-10-06": 1, "2025-10-07": 0, "2025-10-08": 1}
    assert store.meta()["lane_first"] == {"calendar": "2025-09-22"}
    assert {b["label"]: b["avail"] for b in store.hours("2025-10-06", "2025-10-07")["blocks"]} == {
        "Harbour fair": "free", "Imaginary Algebra": "busy", "Lighthouse United match": "readonly"}


def test_hour_blocks_carry_the_first_exact_moment(tmp_path):
    path = db.init_db(tmp_path / "h.sqlite")
    with closing(db.connect(path)) as conn, conn:
        batch = Batch(conn, "whatsapp-export", tmp_path / "chat.txt", "test")
        for minute in (7, 11):
            batch.event(f"m{minute}", "whatsapp", dt.datetime(2025, 5, 5, 9, minute, tzinfo=dt.timezone.utc), title="Chat")
    block, = Store(path, Decisions(tmp_path / "d.sqlite"), require_synthetic=False).hours("2025-05-05", "2025-05-05")["blocks"]
    assert block["n"] == 2 and block["at"] - block["t0"] == 7 * 60_000
