"""The YouTube Music Takeout importer. Every track and artist here is invented."""
import contextlib
import datetime as dt
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from defter.changes import delta
from defter.life import unpack_takeout
from defter.site import source_cards
from defter.store import refresh
from defter.timeline import search
from defter.youtube_music import collapse_repeats, parse_history

HISTORY = "Takeout/YouTube and YouTube Music/history/watch-history.json"


def entry(video, title, artist, time, header="YouTube Music", host="music", **more):
    record = {"header": header, "title": f"Watched {title}", "time": time,
              "titleUrl": f"https://{host}.youtube.com/watch?v={video}", **more}
    if artist:
        record["subtitles"] = [{"name": f"{artist} - Topic", "url": "https://www.youtube.com/channel/x"}]
    return record


PLAYS = [
    entry("aaa", "Paper Boats", "The Invented", "2026-11-03T18:00:00.500Z"),
    entry("aaa", "Paper Boats", "The Invented", "2026-11-03T18:00:40Z"),  # repeat within a minute
    entry("aaa", "Paper Boats", "The Invented", "2026-11-03T18:05:00Z"),
    entry("bbb", "Low Tide", "Nobody Real", "2026-11-03T18:03:00Z", header="YouTube", host="music"),
    entry("ccc", "How to tie a knot", None, "2026-11-03T19:00:00Z", header="YouTube", host="www"),  # plain YouTube
    {**entry("ddd", "An advert", "Brand", "2026-11-03T19:01:00Z"), "details": [{"name": "From Google Ads"}]},
    {"header": "YouTube Music", "title": "Watched a video that has been removed", "time": "2026-11-03T19:02:00Z"},
    {"header": "YouTube Music", "title": "Searched for tide", "time": "2026-11-03T19:03:00Z",
     "titleUrl": "https://music.youtube.com/search?q=tide"},
]


def cell(header, body):
    return (f'<div class="outer-cell mdl-cell"><div class="mdl-grid"><div class="header-cell"><p class="mdl-typography--title">'
            f'{header}<br></p></div><div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">{body}<br></div>'
            '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 mdl-typography--text-right"></div>'
            '<div class="content-cell mdl-typography--caption"><b>Products:</b><br>YouTube</div></div></div>')


LINK = '<a href="https://music.youtube.com/watch?v=aaa">Paper &amp; Boats</a>'
CHANNEL = '<a href="https://www.youtube.com/channel/x">The Invented - Topic</a>'


class YouTubeMusicTest(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temporary)
        self.life = self.temporary / "life"
        self.life.mkdir()
        self.db = self.temporary / "cfv.sqlite"

    def takeout(self, name: str, records: list) -> Path:
        path = self.temporary / name
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(HISTORY, json.dumps(records))
            z.writestr("Takeout/YouTube and YouTube Music/history/search-history.json", "[]")
        return path

    def refresh(self):
        refresh(self.db, self.temporary / "vault", life=self.life)
        return closing(sqlite3.connect(self.db))

    def test_only_music_entries_are_read_and_the_wording_is_stripped(self):
        plays = parse_history(json.dumps(PLAYS))
        self.assertEqual([p["video"] for p in plays], ["aaa", "aaa", "aaa", "bbb"])
        self.assertEqual((plays[0]["title"], plays[0]["artist"]), ("Paper Boats", "The Invented"))
        kept = collapse_repeats(sorted(plays, key=lambda p: p["time"]))
        self.assertEqual([(p["video"], p["time"].strftime("%H:%M:%S")) for p in kept],
                         [("aaa", "18:00:00"), ("bbb", "18:03:00"), ("aaa", "18:05:00")])

    def test_html_export_in_english_and_turkish(self):
        english = cell("YouTube Music", f"Watched\xa0{LINK}<br>{CHANNEL}<br>Nov 3, 2026, 9:00:00\u202fPM GMT+03:00")
        turkish = cell("YouTube Music", f"{LINK} adlı videoyu izlediniz<br>{CHANNEL}<br>3 Kas 2026 21:00:00 TRT")
        other = cell("YouTube", "Watched a video that has been removed<br>Nov 3, 2026, 9:00:00 PM TRT")
        for page in (english, turkish):
            play, = parse_history(page + other, "watch-history.html")
            self.assertEqual((play["title"], play["artist"], play["video"]), ("Paper & Boats", "The Invented", "aaa"))
            self.assertEqual(play["time"], dt.datetime(2026, 11, 3, 18, 0, tzinfo=dt.timezone.utc))

    def test_unknown_layouts_are_refused_with_a_reason(self):
        german = [{**PLAYS[0], "title": "Paper Boats angesehen"}]
        for text, name, reason in (('{"plays": []}', "watch-history.json", "unknown JSON layout"),
                                   ('[{"track": "x"}]', "watch-history.json", "unknown JSON layout"),
                                   (json.dumps(german), "watch-history.json", "English or Turkish"),
                                   ("<html><p>history</p></html>", "watch-history.html", "no history cells"),
                                   (cell("YouTube Music", f"Watched {LINK}<br>3. Nov. 2026 21:00"),
                                    "watch-history.html", "unknown date")):
            with self.assertRaisesRegex(ValueError, reason):
                parse_history(text, name)

    def test_unpack_and_refresh_add_each_play_once_across_exports(self):
        counts = unpack_takeout([self.takeout("takeout-1.zip", PLAYS[:3])], self.life)
        self.assertEqual(counts, {"youtube-music": 1})
        with self.refresh():
            pass
        unpack_takeout([self.takeout("takeout-2.zip", PLAYS)], self.life)
        for _ in range(2):
            with self.refresh() as conn:
                rows = conn.execute("SELECT e.title, t.artist, e.local_date, et.played_ms FROM event e "
                                    "JOIN event_track et ON et.event_id=e.id JOIN track t ON t.id=et.track_id "
                                    "WHERE e.kind='play' ORDER BY e.start_utc").fetchall()
                tracks = conn.execute("SELECT count(*) FROM track").fetchone()[0]
                top = search.digest(conn, "2026-11-01", "2026-11-30")["top_tracks"]
        self.assertEqual([r[0] for r in rows], ["Paper Boats", "Low Tide", "Paper Boats"])
        self.assertEqual(rows[0][1:], ("The Invented", "2026-11-03", None))
        self.assertEqual(tracks, 2)
        self.assertEqual([tuple(r) for r in top], [("Paper Boats", "The Invented", 2), ("Low Tide", "Nobody Real", 1)])

    def test_plays_stay_out_of_delta_and_a_bad_file_keeps_them(self):
        (self.temporary / "vault" / "notes").mkdir(parents=True)
        (self.temporary / "vault" / "notes" / "a.md").write_text("# A\n\nplan\n")
        with self.refresh():
            pass
        unpack_takeout([self.takeout("takeout-1.zip", PLAYS)], self.life)
        with self.refresh():
            pass
        self.assertNotIn("play", {c["kind"] for c in delta(self.db, "2000-01-01")["changes"]})
        (self.life / "youtube-music" / "takeout-2-watch-history.json").write_text("not json")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.refresh() as conn:
            conn.row_factory = sqlite3.Row
            card = source_cards.youtube_music(conn, self.life)
        self.assertIn("youtube-music export not imported", errors.getvalue())
        self.assertEqual((card["status"], card["count"]), ("partial", 3))
        self.assertIn("takeout-2", card["i18n"]["en"]["detail"])


if __name__ == "__main__":
    unittest.main()
