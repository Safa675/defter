import asyncio
import json
import os
import sqlite3
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from defter.store import ROOT, TOOLS, lookup, read, refresh

COMMAND = [sys.executable, "-m", "defter"]


class DemoTest(unittest.TestCase):
    def test_distiller_uses_bundled_writer_and_selected_vault(self):
        with tempfile.TemporaryDirectory() as temporary:
            vault = Path(temporary) / "vault"
            vault.mkdir()
            script = """
import runpy
writer = runpy.run_path('defter/tools/distill/brain_distill.py')
entry = dict(kind='decision', topic='demo', title='Use Monday reviews',
             context='A schedule was changed.', result='Reviews use Mondays.',
             evidence='session:codex:demo-review-update', next='')
ok, details = writer['brain_add'](entry, 'demo.md', 'demo', date='2026-10-30')
assert ok, details
"""
            subprocess.run([sys.executable, "-c", script], cwd=ROOT, check=True,
                           env={**os.environ, "BRAIN_REPO": str(vault)}, capture_output=True)
            self.assertEqual(len(list((vault / "inbox").glob("*.md"))), 1)

    def test_existing_agent_can_retrieve_linked_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = Path(temporary) / "demo.sqlite"
            command = [*COMMAND, "load", "--db", str(db)]
            subprocess.run(command, cwd=ROOT, check=True, capture_output=True)
            before = asyncio.run(self.read_demo(db))
            subprocess.run(command, cwd=ROOT, check=True, capture_output=True)
            self.assertEqual(asyncio.run(self.read_demo(db)), before)
            log = [json.loads(line) for line in (db.parent / "queries.jsonl").read_text().splitlines()]
            self.assertEqual({(e["client"], e["tool"]) for e in log},
                             {("test", tool) for tool in ("recall", "read", "delta", "lookup")})
            recalled = next(e for e in log if e["tool"] == "recall")
            self.assertEqual((recalled["args"]["query"], recalled["semantic"]), ("when is the demo review", False))
            self.assertTrue(recalled["top"][0].startswith("note:") and recalled["ms"] >= 0)

    async def read_demo(self, db):
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "defter", "serve", "--db", str(db)], cwd=ROOT,
            env={**os.environ, "DEFTER_QUERY_LOG": str(db.parent / "queries.jsonl"), "DEFTER_CLIENT": "test"},
        )
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            self.assertTrue(all(tool.annotations.read_only_hint for tool in tools))
            names = {tool.name for tool in tools}
            self.assertEqual(names, {"lookup", "recall", "read", "delta", "search", "when", "timeline", "digest",
                                     "people", "photos", "week_page"})
            recalled = await client.call_tool("recall", {"query": "when is the demo review"})
            self.assertFalse(recalled.is_error, recalled.content)
            top = recalled.structured_content["evidence"][0]
            self.assertEqual(top["kind"], "brain_note")
            self.assertFalse(recalled.structured_content["semantic"])
            full = await client.call_tool("read", {"reference": top["reference"]})
            self.assertFalse(full.is_error, full.content)
            self.assertIn("Monday", full.structured_content["text"])
            changed = await client.call_tool("delta", {"since": "2000-01-01"})
            self.assertFalse(changed.is_error, changed.content)
            self.assertEqual({c["change"] for c in changed.structured_content["changes"]}, {"initial"})
            main = await self.call(client, "demo review", "2026-10-30")
            by_kind = {row["kind"]: row for row in main}
            self.assertEqual(len(main), 3)
            self.assertTrue(by_kind["calendar"]["reference"].endswith("demo-review%402026-10-30T07%3A00%3A00%2B00%3A00"))
            self.assertIn("Monday, November 2", by_kind["brain_session"]["excerpt"])
            self.assertEqual(by_kind["brain_note"]["supports"], ["session:codex:demo-review-update"])
            linked = await self.call(client, "scheduling decision", "2026-10-30")
            self.assertEqual({row["kind"] for row in linked}, {"brain_note", "brain_session"})
            calendar_only = await self.call(client, "release review", "2026-11-06")
            self.assertEqual([row["kind"] for row in calendar_only], ["calendar"])
            native = await client.call_tool("search", {"query": "demo review"})
            self.assertFalse(native.is_error)
            self.assertIn("brain_session", str(native.content))
            return main

    async def call(self, client, topic, day):
        result = await client.call_tool("lookup", {"topic": topic, "start": day, "end": day})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content["missing_references"], [])
        return result.structured_content["evidence"]

    def test_redacted_archive_import(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary = Path(temporary)
            extractor = runpy.run_path(str(TOOLS / "extract/brain_extract.py"))
            session = extractor["parse_codex"](ROOT / "fixtures/demo-session.jsonl")
            archive = temporary / "archive"
            archive.mkdir()
            (archive / "conversation.md").write_text(extractor["render"](session)[0])
            db = temporary / "cfv.sqlite"
            refresh(db, temporary / "vault", archive=archive, source_name="archive")
            result = lookup(db, "demo review")["evidence"]
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["kind"], "brain_conversation")
            self.assertEqual(result[0]["reference"], "session:archive:codex:demo-review-update")

    def test_archive_conversations_sharing_a_session_id_stay_separate(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary = Path(temporary)
            archive = temporary / "archive"
            archive.mkdir()
            for name, sid, day in (("a", "shared", "01"), ("b", "shared", "05"), ("c", "solo", "07")):
                (archive / f"{name}.md").write_text(
                    f'---\ntype: "conversation"\nharness: "codex"\nsession_id: "{sid}"\ntitle: "Chat {name}"\n'
                    f'started: "2026-10-{day}T10:00:00+00:00"\n---\nharbour talk {name}\n')
            db = temporary / "cfv.sqlite"
            refresh(db, temporary / "vault", archive=archive, source_name="archive")
            refs = {r["reference"] for r in lookup(db, "harbour talk")["evidence"]}
            self.assertEqual(refs, {"session:archive:codex:shared:a", "session:archive:codex:shared:b",
                                    "session:archive:codex:solo"})

    def test_legacy_exports_are_imported_with_their_yaml_dates(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary = Path(temporary)
            legacy = temporary / "legacy"
            (legacy / "chatgpt").mkdir(parents=True)
            (legacy / "chatgpt" / "2026-07-20-plan.md").write_text(
                "---\ntype: conversation\ntitle: 'I''m planning: the harbour'\nid: chatgpt-1\ndate: '2026-07-20'\n"
                "transcript_import:\n  of: 1\n  harness: chatgpt\n---\n\n**User**: plan the harbour audit\n")
            (legacy / "cursor-chat.md").write_text(
                "---\ntype: conversation\ntitle: Harbour code\nupdated_at: '2026-08-21T17:02:10.000Z'\n"
                "embed_skip:\n  reason: oversized\ntags:\n  - cursor-export\nsource_tool: cursor\n---\n\nharbour code review\n")
            (legacy / "notes.md").write_text("---\ntype: note\ntitle: Not a chat\n---\nharbour\n")
            db = temporary / "cfv.sqlite"
            refresh(db, temporary / "vault", legacy=legacy)
            found = {r["reference"]: r for r in lookup(db, "harbour")["evidence"]}
            self.assertEqual({ref: (r["title"], r["timestamp"]) for ref, r in found.items()}, {
                "session:legacy:chatgpt/2026-07-20-plan": ("I'm planning: the harbour", "2026-07-20T00:00:00Z"),
                "session:legacy:cursor-chat": ("Harbour code", "2026-08-21T17:02:10Z")})
            self.assertIn("plan the harbour audit", read(db, "session:legacy:chatgpt/2026-07-20-plan")["text"])

    def test_load_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = Path(temporary) / "existing.sqlite"
            db.write_text("keep this file")
            result = subprocess.run([*COMMAND, "load", "--db", str(db)], cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Refusing to replace", result.stderr)
            self.assertEqual(db.read_text(), "keep this file")

    def test_maintenance_to_cfv_and_failed_refresh_preserves_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary = Path(temporary)
            db, vault = temporary / "cfv.sqlite", temporary / "vault"
            trace = temporary / "traces"
            trace.mkdir()
            fixture = ROOT / "fixtures/demo-session.jsonl"
            (trace / fixture.name).write_bytes(fixture.read_bytes())
            add = [*COMMAND, "memory", "--vault", str(vault), "add",
                   "--kind", "decision", "--topic", "demo", "--title", "Monday scheduling decision",
                   "--context", "A review schedule changed.", "--result", "Future demo reviews will be on Mondays.",
                   "--evidence", "session:codex:demo-review-update", "--date", "2026-10-30"]
            for _ in range(2):
                subprocess.run(add, cwd=ROOT, check=True, capture_output=True)
            self.assertEqual(len(list((vault / "inbox").glob("*.md"))), 1)
            subprocess.run([*COMMAND, "memory", "--vault", str(vault), "consolidate"],
                           cwd=ROOT, check=True, capture_output=True)
            refresh(db, vault, [ROOT / "fixtures/demo-calendar.ics"], trace)
            before = lookup(db, "scheduling decision")
            self.assertEqual({r["kind"] for r in before["evidence"]}, {"brain_note", "brain_session"})
            refresh(db, vault, sessions=trace)
            self.assertEqual(lookup(db, "scheduling decision"), before)
            self.assertEqual(len(lookup(db, "release review")["evidence"]), 1)
            # A duplicate session ID aborts the staged import, preserving the live snapshot.
            (trace / "duplicate.jsonl").write_bytes(fixture.read_bytes())
            with self.assertRaises(sqlite3.IntegrityError):
                refresh(db, vault, sessions=trace)
            self.assertEqual(lookup(db, "scheduling decision"), before)
            # A private refreshed database cannot be replaced by the fixture loader.
            result = subprocess.run([*COMMAND, "load", "--db", str(db)], cwd=ROOT, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            # Removing the source leaves a visibly unresolved note citation.
            (trace / "duplicate.jsonl").unlink()
            (trace / fixture.name).unlink()
            refresh(db, vault, sessions=trace)
            self.assertEqual(lookup(db, "scheduling decision")["missing_references"],
                             ["session:codex:demo-review-update"])

    def test_curated_notes_are_indexed_by_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary = Path(temporary)
            vault, db = temporary / "vault", temporary / "cfv.sqlite"
            notes = vault / "notes"
            (notes / "topics").mkdir(parents=True)
            (notes / "topics" / "harbour.md").write_text("# Harbour project\n\nThe harbour pilot uses weekly audits.\n")
            (notes / "topics" / "İzmir-ofis.md").write_text(
                '---\ntitle: "Office plan"\nupdated: 2026-11-02\ntags:\n  - office\n---\nThe office move needs a lease.\n')
            (notes / "INDEX.md").write_text("# Index\n\nSee note:topics/harbour for the harbour pilot.\n")
            (notes / "empty.md").write_text("---\ntitle: Empty\n---\n\n")
            refresh(db, vault)
            harbour = lookup(db, "harbour pilot")
            found = {r["reference"]: r for r in harbour["evidence"]}
            self.assertEqual(set(found), {"note:topics/harbour", "note:INDEX"})
            self.assertEqual(found["note:INDEX"]["supports"], ["note:topics/harbour"])
            self.assertEqual(found["note:topics/harbour"]["title"], "Harbour project")
            self.assertEqual(harbour["missing_references"], [])
            office = lookup(db, "lease")["evidence"]
            self.assertEqual([(r["reference"], r["title"], r["timestamp"][:10]) for r in office],
                             [("note:topics/%C4%B0zmir-ofis", "Office plan", "2026-11-02")])
            conn = sqlite3.connect(db)
            count = conn.execute("SELECT count(*) FROM event WHERE kind='brain_note'").fetchone()[0]
            conn.close()
            self.assertEqual(count, 3)


if __name__ == "__main__":
    unittest.main()
