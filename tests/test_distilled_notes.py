"""Distilled notes: who wrote each log entry, and the archive path that ties a distilled note to its conversation."""
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

SITE_SRC = Path(__file__).resolve().parents[1] / "third_party/cfv/src/site"
if str(SITE_SRC) not in sys.path:
    sys.path.insert(0, str(SITE_SRC))

from cfv_site import record_search  # noqa: E402

from defter.recall import recall  # noqa: E402
from defter.store import note_origin, read, refresh  # noqa: E402

CITED = "conversations/claude-code/2026/11/20261110-1606-aaaa.md"


def log_entry(source, evidence, name, model=None):
    model_line = f"model: {model}\n" if model else ""
    return (f"---\ntype: note\ntitle: \"Entry from {source}\"\nkind: fact\ntopic: bilun\ndate: 2026-11-10\n"
            f"source: {source}\n{model_line}id: {name}\n---\n\n# Entry from {source}\n\n- **Evidence:** {evidence}\n")


class DistilledNotesTest(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp())
        vault, root = self.temporary / "vault", self.temporary / "archive"
        log = vault / "notes" / "log" / "2026"
        log.mkdir(parents=True)
        entries = {
            "brain-distill": f"auto-distill ({CITED}): Safa's message on 10 Nov.",
            "distill": "auto-distill-history (conversations/codex/2026/10/20261001-0900-cccc.md): an older run.",
            "claude-code": "session notes",
            "codex": "session notes",
            "opencode": "session notes",
            "extension": "session notes",
            # A hand-written entry that quotes a citation is still not distilled.
            "manual": f"copied from auto-distill ({CITED}) by hand",
        }
        for number, (source, evidence) in enumerate(entries.items()):
            model = "claude-opus-5-5" if source == "brain-distill" else None
            (log / f"2026-11-10-entry-{number}.md").write_text(
                log_entry(source, evidence, f"id{number}", model=model), encoding="utf-8")

        chat = root / CITED
        chat.parent.mkdir(parents=True)
        chat.write_text('---\ntype: "conversation"\nharness: "claude-code"\nsession_id: "aaaa"\n'
                        'model: "claude-opus-5-5"\n'
                        'title: "Bilun planning"\nstarted: "2026-11-10T13:06:00+00:00"\n---\nWe planned the pilot.\n')
        # An older export at the same path under legacy/: it must not be taken for the cited conversation.
        older = root / "legacy" / CITED
        older.parent.mkdir(parents=True)
        older.write_text("---\ntype: conversation\ntitle: Old export\nupdated_at: '2025-01-01T10:00:00Z'\n---\n\nOld text.\n")

        self.db = self.temporary / "cfv.sqlite"
        refresh(self.db, vault, archive=root / "conversations", source_name="archive", legacy=root / "legacy")
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.temporary)

    def payloads(self, kind):
        rows = self.conn.execute("SELECT id, title, payload FROM event WHERE kind=?", (kind,)).fetchall()
        return {row["title"]: (row["id"], json.loads(row["payload"])) for row in rows}

    def test_every_source_maps_to_one_origin(self):
        self.assertEqual({source: note_origin(source) for source in (
            "brain-distill", "distill", "claude-code", "codex", "opencode", "extension", "manual", "new-harness", None)}, {
            "brain-distill": "distilled", "distill": "distilled", "claude-code": "agent", "codex": "agent",
            "opencode": "agent", "extension": "agent", "manual": "manual", "new-harness": "agent", None: None})
        origins = {title: payload.get("note_origin") for title, (_, payload) in self.payloads("brain_note").items()}
        self.assertEqual(origins["Entry from brain-distill"], "distilled")
        self.assertEqual(origins["Entry from distill"], "distilled")
        self.assertEqual(origins["Entry from codex"], "agent")
        self.assertEqual(origins["Entry from manual"], "manual")

    def test_distilled_entries_keep_the_cited_path_and_others_do_not(self):
        notes = self.payloads("brain_note")
        self.assertEqual(notes["Entry from brain-distill"][1]["source_conversation"], CITED)
        self.assertEqual(notes["Entry from distill"][1]["source_conversation"],
                         "conversations/codex/2026/10/20261001-0900-cccc.md")
        self.assertNotIn("source_conversation", notes["Entry from manual"][1])
        self.assertNotIn("source_conversation", notes["Entry from codex"][1])

    def test_archive_paths_match_the_citation_and_keep_legacy_apart(self):
        chats = self.payloads("brain_conversation")
        chat_id, chat = chats["Bilun planning"]
        older_id, older = chats["Old export"]
        self.assertEqual(chat["archive_path"], CITED)
        self.assertEqual(older["archive_path"], "legacy/" + CITED)

        self.assertEqual(record_search.conversation_for(self.conn, CITED)["id"], chat_id)
        linked = record_search.distilled_from(self.conn, CITED)
        self.assertEqual((linked["total"], [n["title"] for n in linked["items"]]), (1, ["Entry from brain-distill"]))
        self.assertEqual(record_search.distilled_from(self.conn, older["archive_path"])["total"], 0)
        self.assertNotEqual(older_id, chat_id)

    def test_responder_model_is_stored_and_returned_by_recall_and_read(self):
        notes = self.payloads("brain_note")
        chats = self.payloads("brain_conversation")
        self.assertEqual(notes["Entry from brain-distill"][1].get("model"), "claude-opus-5-5")
        self.assertNotIn("model", notes["Entry from manual"][1])
        self.assertEqual(chats["Bilun planning"][1].get("model"), "claude-opus-5-5")
        self.assertEqual(read(self.db, "note:id0")["model"], "claude-opus-5-5")
        self.assertEqual(read(self.db, "session:archive:claude-code:aaaa")["model"], "claude-opus-5-5")
        hits = recall(self.db, "Bilun planning", conversations=4)["evidence"]
        chat_hit = next(h for h in hits if h["reference"] == "session:archive:claude-code:aaaa")
        self.assertEqual(chat_hit["model"], "claude-opus-5-5")


if __name__ == "__main__":
    unittest.main()
