import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from defter import store


class MilestonesTest(unittest.TestCase):
    def test_milestones_yaml_and_note_frontmatter_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            (vault / "notes" / "log" / "2026").mkdir(parents=True)
            (vault / "notes" / "topics").mkdir(parents=True)

            (vault / "notes" / "topics" / "demo.md").write_text("# Demo Topic\n\nCore summary.\n", encoding="utf-8")
            (vault / "notes" / "log" / "2026" / "2026-11-09-demo.md").write_text(
                "---\n"
                "id: abc123\n"
                "date: 2026-11-09\n"
                "kind: decision\n"
                "topic: demo\n"
                "source: manual\n"
                "title: \"Switched target ICP\"\n"
                "---\n\n"
                "# Switched target ICP\n\nDetails here.\n",
                encoding="utf-8",
            )
            (vault / "notes" / "milestones.yaml").write_text(
                "eras:\n"
                "  - id: demo-era\n"
                "    title: Demo Era\n"
                "    start: 2026-05-01\n"
                "    end: 2026-12-01\n"
                "    category: work\n"
                "    note_ref: note:topics/demo\n"
                "    summary: Main product sprint.\n\n"
                "milestones:\n"
                "  - date: 2026-10-24\n"
                "    title: Hackathon 1st Place\n"
                "    category: win\n"
                "    note_ref: note:topics/demo\n"
                "    summary: Won first place.\n",
                encoding="utf-8",
            )

            db_path = root / "cfv.sqlite"
            store.refresh(db_path, vault)

            with closing(sqlite3.connect(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                note = conn.execute(
                    "SELECT payload FROM event WHERE kind='brain_note' AND external_id='abc123'"
                ).fetchone()
                self.assertIsNotNone(note)
                np = json.loads(note["payload"])
                self.assertEqual(np["note_kind"], "decision")
                self.assertEqual(np["topic"], "demo")
                self.assertEqual(np["note_source"], "manual")

                ms = conn.execute("SELECT title, local_date, body, payload FROM event WHERE kind='milestone'").fetchone()
                self.assertIsNotNone(ms)
                self.assertEqual((ms["title"], ms["local_date"], ms["body"]), ("Hackathon 1st Place", "2026-10-24", "Won first place."))
                self.assertEqual(json.loads(ms["payload"])["category"], "win")

                era = conn.execute("SELECT title, local_date, payload FROM event WHERE kind='era'").fetchone()
                self.assertIsNotNone(era)
                self.assertEqual((era["title"], era["local_date"]), ("Demo Era", "2026-05-01"))
                self.assertEqual(json.loads(era["payload"])["end_date"], "2026-12-01")

    def test_brain_add_milestone_roundtrip_into_tier1_window(self):
        from defter.site.data import Store
        from defter.tools.brain import brain

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            (vault / "notes").mkdir(parents=True)
            rc = brain.main([
                "--repo", str(vault), "add",
                "--kind", "event",
                "--topic", "bilun",
                "--title", "TÜBİTAK BiGG Mükemmeliyet Mührü",
                "--date", "2026-12-30",
                "--context", "PRODİS sonuçları açıklandı",
                "--result", "1.35M TL / %3 mühür kazanıldı",
                "--milestone",
            ])
            self.assertEqual(rc, 0)
            inbox_files = list((vault / "inbox").glob("*.md"))
            self.assertEqual(len(inbox_files), 1)
            self.assertIn("milestone: true", inbox_files[0].read_text(encoding="utf-8"))

            rc = brain.main(["--repo", str(vault), "consolidate"])
            self.assertEqual(rc, 0)
            dist_files = list((vault / "distillations" / "2026").glob("*.md"))
            self.assertEqual(len(dist_files), 1)
            self.assertIn("milestone: true", dist_files[0].read_text(encoding="utf-8"))

            db_path = root / "cfv.sqlite"
            store.refresh(db_path, vault)
            w = Store(db_path=db_path).window("2026-01-01", "2027-01-05")
            titles = [m["title"] for m in w["milestones"]]
            self.assertIn("TÜBİTAK BiGG Mükemmeliyet Mührü", titles)
            hit = next(m for m in w["milestones"] if m["title"] == "TÜBİTAK BiGG Mükemmeliyet Mührü")
            self.assertEqual(hit["tier"], 1)


if __name__ == "__main__":
    unittest.main()
