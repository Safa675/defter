"""The Strava bulk-export importer. Every activity here is invented."""
import contextlib
import csv
import datetime as dt
import io
import os
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from defter.changes import delta
from defter.site import activities, connections
from defter.store import refresh
from defter.strava import LEDGER, parse_activities

# Repeated names as in the real table: the first Distance and Elapsed Time are what the site shows.
HEADER = ("Activity ID,Activity Date,Activity Name,Activity Type,Activity Description,Elapsed Time,Distance,"
          "Max Heart Rate,Filename,Elapsed Time,Moving Time,Distance,Elevation Gain,Max Heart Rate,"
          "Average Heart Rate,Calories\n")
RUN = ('101,"Nov 3, 2026, 4:30:00 AM",Harbour loop,Run,,3200,9.01,171,activities/101.gpx,3200.0,3096.0,9009.5,'
       '42.0,171.0,152.4,640.0\n')
RIDE = '102,"4 Nov 2026, 22:30:00",Night ride,Ride,,1800,"1,012.00",,,1800.0,1700.0,12000.0,,,,\n'
EXPORT = HEADER + RUN + RIDE


class StravaTest(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp())
        self.life = self.temporary / "life"
        self.folder = self.life / "strava"
        self.folder.mkdir(parents=True)
        self.vault = self.temporary / "vault"
        self.vault.mkdir()
        self.db = self.temporary / "cfv.sqlite"
        patch = mock.patch.dict(os.environ, {"BRAIN_REPO": str(self.vault)})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.temporary)

    def export(self, name: str, table: str, age: int = 0):
        path = self.folder / name
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("activities.csv", table)
            z.writestr("activities/101.gpx", "<gpx><trkpt lat='1.0' lon='2.0'/></gpx>")
        stamp = 1_700_000_000 - age
        os.utime(path, (stamp, stamp))

    def refresh(self):
        refresh(self.db, self.temporary / "other-vault", life=self.life)
        return closing(sqlite3.connect(self.db))

    def ledger(self) -> list[dict]:
        with (self.vault / LEDGER).open(encoding="utf-8", newline="") as source:
            return list(csv.DictReader(source))

    def test_the_later_columns_give_metres_and_seconds(self):
        run, ride = parse_activities(EXPORT)
        self.assertEqual((run["distance_m"], run["moving_s"], run["elapsed_s"], run["max_hr"]),
                         (9009.5, 3096.0, 3200.0, 171.0))
        self.assertEqual(run["start"], dt.datetime(2026, 11, 3, 4, 30, tzinfo=dt.timezone.utc))
        self.assertEqual((ride["distance_m"], ride["calories"], ride["avg_hr"]), (12000.0, None, None))
        self.assertEqual(ride["start"].hour, 22)

    def test_a_single_distance_column_has_no_known_unit(self):
        row, = parse_activities('Activity ID,Activity Date,Activity Type,Distance\n1,"Nov 3, 2026, 1:00:00 PM",Run,5\n')
        self.assertIsNone(row["distance_m"])

    def test_unknown_layouts_are_refused_with_a_reason(self):
        for table in ("Etkinlik Kimliği,Etkinlik Tarihi\n1,2\n", "",
                      HEADER + RUN.replace("Nov 3, 2026, 4:30:00 AM", "3 Kasım 2026 04:30"),
                      HEADER + RUN.replace("101,", "abc,", 1)):
            with self.assertRaisesRegex(ValueError, "activities.csv"):
                parse_activities(table)

    def test_import_makes_events_and_a_ledger_once(self):
        self.export("export.zip", EXPORT)
        for _ in range(2):
            with self.refresh() as conn:
                rows = conn.execute("SELECT external_id, kind, local_date, start_utc, end_utc, title, body, lat, "
                                    "lon FROM event WHERE kind='workout' ORDER BY external_id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][:6], ("101", "workout", "2026-11-03", "2026-11-03T04:30:00Z",
                                       "2026-11-03T05:23:20Z", "Harbour loop"))
        self.assertEqual(rows[0][6], "Run · 9.01 km · 51:36 · 5:44/km · HR 152")
        self.assertEqual(rows[0][7:], (None, None))  # no route is stored
        self.assertEqual(rows[1][2], "2026-11-05")  # 22:30 UTC is the next day in Istanbul
        first = self.ledger()
        self.assertEqual([r["source"] for r in first], ["101", "102"])
        self.assertEqual((first[0]["date"], first[0]["start_time"], first[0]["distance_km"], first[0]["calories"],
                          first[0]["avg_pace_s_per_km"]), ("2026-11-03", "07:30", "9.01", "640", "344"))
        self.assertEqual(first[1]["avg_pace_s_per_km"], "")  # pace only for activities on foot
        self.assertFalse((self.temporary / "other-vault" / LEDGER).exists())  # BRAIN_REPO names the vault

    def test_a_newer_export_updates_rows_and_keeps_your_notes_and_manual_rows(self):
        self.export("old.zip", EXPORT, age=100)
        with self.refresh():
            pass
        text = (self.vault / LEDGER).read_text(encoding="utf-8")
        lines = text.splitlines()
        lines[1] += "felt good"
        lines.append("2026-11-01,,Padel,With friends,,3600,,,,,400,,by hand")
        (self.vault / LEDGER).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.export("new.zip", HEADER + RUN.replace("Harbour loop", "Harbour long loop") +
                    RUN.replace("101,", "103,").replace("Nov 3", "Nov 6"))
        with self.refresh() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM event WHERE kind='workout'").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT title FROM event WHERE external_id='101'").fetchone()[0],
                             "Harbour long loop")
        rows = {r["source"]: r for r in self.ledger()}
        self.assertEqual(sorted(rows), ["", "101", "102", "103"])
        self.assertEqual((rows["101"]["name"], rows["101"]["note"]), ("Harbour long loop", "felt good"))
        self.assertEqual(rows[""]["note"], "by hand")

    def test_a_bad_export_keeps_earlier_records_and_says_why(self):
        self.export("good.zip", EXPORT, age=100)
        with self.refresh():
            pass
        self.export("turkish.zip", "Etkinlik Kimliği,Etkinlik Tarihi\n1,2\n")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.refresh() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM event WHERE kind='workout'").fetchone()[0], 2)
            card = connections.source_cards.strava(self._rows(conn), self.life)
        self.assertIn("English (US)", errors.getvalue())
        self.assertEqual(card["status"], "partial")
        self.assertIn("English (US)", card["i18n"]["en"]["detail"])
        (self.folder / "turkish.zip").unlink()
        with self.refresh() as conn:
            self.assertEqual(connections.source_cards.strava(self._rows(conn), self.life)["status"], "connected")

    @staticmethod
    def _rows(conn):
        conn.row_factory = sqlite3.Row
        return conn

    def test_workouts_stay_out_of_delta_and_the_site_reads_the_ledger(self):
        (self.temporary / "other-vault" / "notes").mkdir(parents=True)
        (self.temporary / "other-vault" / "notes" / "a.md").write_text("# A\n\nplan\n")
        with self.refresh():
            pass
        self.export("export.zip", EXPORT)
        with self.refresh():
            pass
        self.assertNotIn("workout", {c["kind"] for c in delta(self.db, "2000-01-01")["changes"]})
        now = dt.datetime(2026, 11, 7, 12, tzinfo=dt.timezone.utc)
        data = activities.read(self.vault, now=now)
        self.assertEqual(data["today"], "2026-11-07")
        self.assertEqual([(a["date"], a["calories"]) for a in data["activities"]],
                         [("2026-11-05", None), ("2026-11-03", 640.0)])
        self.assertEqual(activities.read(self.temporary / "nowhere")["activities"], [])


if __name__ == "__main__":
    unittest.main()
