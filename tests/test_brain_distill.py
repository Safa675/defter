"""Dating of distilled entries, offsets and chunked reads: python3 -m unittest tools/distill/test_brain_distill.py"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "defter" / "tools" / "distill"))
import brain_distill as d  # noqa: E402

BASE = {"kind": "event", "topic": "bilun", "title": "Met the hospital IT team", "context": "A meeting happened.",
        "result": "They agreed to a pilot.", "evidence": "stated", "next": ""}


class EntryDayTest(unittest.TestCase):
    def test_default_is_the_session_day(self):
        self.assertEqual(d.entry_day("", "2026-11-17", "event"), "2026-11-17")
        self.assertEqual(d.entry_day(None, "2026-11-17", "decision"), "2026-11-17")
        self.assertIsNone(d.entry_day("2026-11-03", None, "event"))

    def test_a_stated_earlier_day_wins(self):
        self.assertEqual(d.entry_day("2026-11-03", "2026-11-17", "event"), "2026-11-03")
        self.assertEqual(d.entry_day("2026-11-03T10:00", "2026-11-17", "fact"), "2026-11-03")

    def test_nonsense_and_implausible_days_fall_back(self):
        for raw in ("yesterday", "2026-13-40", "2026-11-18", "2020-01-01", 5):
            self.assertEqual(d.entry_day(raw, "2026-11-17", "event"), "2026-11-17", raw)

    def test_a_todo_keeps_the_session_day_whatever_the_model_says(self):
        self.assertEqual(d.entry_day("2026-11-03", "2026-11-17", "todo"), "2026-11-17")

    def test_validate_carries_the_day(self):
        ce, why = d.validate(dict(BASE, date="2026-11-03"), session_day="2026-11-17")
        self.assertEqual((why, ce["date"]), (None, "2026-11-03"))
        ce, _ = d.validate(BASE, session_day="2026-11-17")
        self.assertEqual(ce["date"], "2026-11-17")
        ce, _ = d.validate(BASE)
        self.assertIsNone(ce["date"])


class ChunkDayTest(unittest.TestCase):
    FM = {"started": "2026-10-24T12:42:24.101000+00:00", "ended": "2026-11-05T18:27:29.792000+00:00"}

    def test_first_part_is_the_start_day_later_parts_the_end_day(self):
        self.assertEqual(d.chunk_day(self.FM, 0), "2026-10-24")
        self.assertEqual(d.chunk_day(self.FM, 60_000), "2026-11-05")

    def test_local_day_not_utc_day(self):
        with mock.patch.dict(os.environ, {"TZ": "Europe/Istanbul"}):
            time = __import__("time")
            time.tzset()
            self.assertEqual(d.local_day("2026-11-05T22:30:00+00:00"), "2026-11-06")
        time.tzset()

    def test_missing_dates_fall_back(self):
        self.assertEqual(d.chunk_day({"started": "2026-10-24T12:42:24+00:00"}, 9), "2026-10-24")
        self.assertEqual(d.chunk_day({}, 9), d.dt.date.today().isoformat())
        self.assertEqual(d.local_day("garbage"), "")


class RunTest(unittest.TestCase):
    """main() end to end against a temporary archive, with a fake model that records each call and returns no entries."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.calls = self.tmp / "calls.jsonl"
        fake = self.tmp / "fake_model.py"
        fake.write_text("import json, re, sys\np = sys.stdin.read()\n"
                        f"open({str(self.calls)!r}, 'a').write(json.dumps(re.search(r'SESSION DATE: (\\S+)', p).group(1)) + '\\n')\n"
                        "print('{\"entries\": []}')\n")
        self.rel = "conversations/claude-code/2026/10/20261024-1242-e392311d.md"
        self.conv = self.tmp / "archive" / self.rel
        self.conv.parent.mkdir(parents=True)
        self.state = self.tmp / "state"
        self.state.mkdir()
        patches = [mock.patch.object(d, "ARCHIVE", self.tmp / "archive"), mock.patch.object(d, "STATE_DIR", self.state),
                   mock.patch.object(d, "REPO", self.tmp / "repo"),
                   mock.patch.dict(os.environ, {"BRAIN_DISTILL_CMD": f"{sys.executable} {fake}"}),
                   mock.patch.object(sys, "argv", ["brain_distill.py"])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write(self, n_lines):
        head = ('---\ntitle: "t"\nstarted: "2026-10-24T12:42:24+00:00"\nended: "2026-11-05T18:27:29+00:00"\n---\n\n')
        self.conv.write_text(head + "".join(f"**user** · 12:{i % 60:02d}Z\nline {i} " + "x" * 80 + "\n" for i in range(n_lines)))
        return self.conv.stat().st_size

    def set_offset(self, off):
        (self.state / "state.json").write_text(json.dumps({"done": {self.rel: off}}))

    def offset(self):
        return json.loads((self.state / "state.json").read_text())["done"][self.rel]

    def days(self):
        return [json.loads(l) for l in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_a_long_conversation_is_read_to_its_end_in_one_run(self):
        size = self.write(1500)  # ~160 KB: three chunks
        self.set_offset(0)
        self.assertEqual(d.main(), 0)
        self.assertEqual(self.offset(), size)
        self.assertEqual(self.days(), ["2026-10-24", "2026-11-05", "2026-11-05"])

    def test_a_shrunk_file_is_not_read_again(self):
        size = self.write(100)
        self.set_offset(size + 33)  # brain-extract redacted a secret after the file was read
        self.assertEqual(d.main(), 0)
        self.assertEqual(self.offset(), size)
        self.assertEqual(self.days(), [])

    def test_appended_text_is_read_from_the_offset(self):
        size = self.write(100)
        self.set_offset(size - 5000)
        d.main()
        self.assertEqual((self.offset(), self.days()), (size, ["2026-11-05"]))

    def test_brain_add_forwards_model_flag_when_present(self):
        entry = {"kind": "fact", "topic": "bilun", "title": "Model test", "context": "Testing model flag.",
                 "result": "Responder model is kept.", "evidence": "session", "next": ""}
        seen = []
        fake_run = mock.Mock(return_value=mock.Mock(returncode=0, stdout="ok\n", stderr=""))
        with mock.patch.object(d.subprocess, "run", side_effect=lambda cmd, **kw: (seen.append(cmd), fake_run())[1]):
            d.brain_add(entry, self.rel, "e392311d", date="2026-11-05", model="claude-opus-5-5")
            d.brain_add(entry, self.rel, "e392311d", date="2026-11-05", model="")
        self.assertIn("--model", seen[0])
        self.assertEqual(seen[0][seen[0].index("--model") + 1], "claude-opus-5-5")
        self.assertNotIn("--model", seen[1])


if __name__ == "__main__":
    unittest.main()
