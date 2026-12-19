import json
import runpy
import sqlite3
import tempfile
import unittest
from pathlib import Path

EXTRACT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "defter/tools/extract/brain_extract.py"))
iter_opencode = EXTRACT["iter_opencode"]

MODEL = json.dumps({"id": "muse-ember-1.1-free", "providerID": "opencode", "variant": "max"})


def v2_db(path):
    c = sqlite3.connect(path)
    c.executescript(
        "create table session_v2 (id text, parent_id text, title text, directory text, model text,"
        " time_created integer, time_updated integer);"
        "create table session_message (id text, session_id text, type text, seq integer,"
        " time_created integer, time_updated integer, data text);"
        "create table session_part (message_id text, session_id text, ordinal integer, type text,"
        " call_id text, time_created integer, time_updated integer, data text);"
    )
    c.execute("insert into session_v2 values ('ses_a', null, 'Fonts', '/home/x', ?, 1796462765147, 1796462999000)",
              (MODEL,))
    c.execute("insert into session_v2 values ('ses_child', 'ses_a', 'Subagent', '/home/x', ?, 1796462765200, 1796462765300)",
              (MODEL,))
    messages = [
        ("m1", "system", 1, 1796462765200, {"text": "Today's date is now: Fri Dec 11 2026"}),
        ("m2", "user", 2, 1796462765310, {"text": "install the fonts", "metadata": {"displayText": "install the fonts"}}),
        ("m3", "assistant", 3, 1796462765324, {"time": {"created": 1796462765324}}),
        ("m4", "idle", 4, 1796462984015, {"outcome": "succeeded"}),
        ("m5", "synthetic", 5, 1796462990000, {"text": "shell output"}),
        ("m6", "user", 6, 1796462995000, {"metadata": {"displayText": "only display text"}}),
    ]
    for mid, kind, seq, ts, data in messages:
        c.execute("insert into session_message values (?, 'ses_a', ?, ?, ?, ?, ?)",
                  (mid, kind, seq, ts, ts, json.dumps(data)))
    parts = [
        (0, "reasoning", {"type": "reasoning", "text": "private chain of thought"}),
        (1, "tool", {"type": "tool", "name": "bash", "state": {"status": "completed", "input": {"command": "ls fonts"}}}),
        (2, "text", {"type": "text", "text": "Installed the fonts."}),
    ]
    for ordinal, kind, data in parts:
        c.execute("insert into session_part values ('m3', 'ses_a', ?, ?, null, ?, ?, ?)",
                  (ordinal, kind, 1796462766000 + ordinal, 1796462766000 + ordinal, json.dumps(data)))
    c.commit()
    c.close()


def v1_db(path):
    c = sqlite3.connect(path)
    c.executescript(
        "create table session (id text, parent_id text, title text, directory text, model text,"
        " time_created integer, time_updated integer);"
        "create table message (id text, session_id text, time_created integer, data text);"
        "create table part (id text, message_id text, session_id text, time_created integer, data text);"
    )
    c.execute("insert into session values ('old', null, 'Old chat', '/home/x', 'plain-model', 1760000000000, 1760000100000)")
    c.execute("insert into message values ('u', 'old', 1760000000001, ?)", (json.dumps({"role": "user"}),))
    c.execute("insert into message values ('a', 'old', 1760000000002, ?)", (json.dumps({"role": "assistant"}),))
    c.execute("insert into part values ('p1', 'u', 'old', 1760000000001, ?)", (json.dumps({"type": "text", "text": "hello"}),))
    c.execute("insert into part values ('p2', 'a', 'old', 1760000000002, ?)", (json.dumps({"type": "text", "text": "hi"}),))
    c.commit()
    c.close()


class OpenCodeExtractTest(unittest.TestCase):
    def test_v2_store_yields_user_and_assistant_turns_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "opencode.db"
            v2_db(db)
            sessions = list(iter_opencode(str(db)))
        self.assertEqual([s.sid for s in sessions], ["ses_a"])
        s = sessions[0]
        self.assertEqual((s.title, s.cwd, s.model), ("Fonts", "/home/x", "opencode/muse-ember-1.1-free"))
        self.assertEqual([t.role for t in s.turns], ["user", "assistant", "user"])
        self.assertEqual(s.turns[0].text, "install the fonts")
        self.assertEqual(s.turns[1].text, "Installed the fonts.")
        self.assertEqual(len(s.turns[1].tools), 1)
        self.assertIn("ls fonts", str(s.turns[1].tools[0]))
        self.assertEqual(s.turns[2].text, "only display text")
        joined = " ".join(t.text for t in s.turns)
        for left_out in ("private chain of thought", "shell output", "Today's date"):
            self.assertNotIn(left_out, joined)

    def test_v1_store_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "opencode.db"
            v1_db(db)
            sessions = list(iter_opencode(str(db)))
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].model, "plain-model")
        self.assertEqual([(t.role, t.text) for t in sessions[0].turns], [("user", "hello"), ("assistant", "hi")])

    def test_unknown_schema_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "opencode.db"
            sqlite3.connect(db).execute("create table other (x)").connection.close()
            self.assertEqual(list(iter_opencode(str(db))), [])


if __name__ == "__main__":
    unittest.main()
