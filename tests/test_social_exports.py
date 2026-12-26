"""The LinkedIn and Instagram export importers. Every person and message here is invented."""
import contextlib
import csv
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from defter import instagram, linkedin
from defter.changes import delta
from defter.site import record_search, source_cards
from defter.store import refresh

ME = "https://www.linkedin.com/in/ben-sample"
ADA = "https://www.linkedin.com/in/ada-example/"
CEM = "https://www.linkedin.com/in/cem-invented"
HEADER = ["CONVERSATION ID", "CONVERSATION TITLE", "FROM", "SENDER PROFILE URL", "TO", "RECIPIENT PROFILE URLS",
          "DATE", "SUBJECT", "CONTENT", "FOLDER", "IS MESSAGE DRAFT"]


def table(rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(HEADER)
    writer.writerows(rows)
    return out.getvalue()


def message(conversation, sender, to, date, content, folder="INBOX", draft="No"):
    return [conversation, "", sender[0], sender[1], to[0], to[1], date, "", content, folder, draft]


BEN, ADA_P, CEM_P = ("Ben Sample", ME), ("Ada Example, PhD", ADA), ("Cem Invented", CEM)
MESSAGES = [
    message("c1", ADA_P, BEN, "2026-11-03 09:00:00 UTC", "<p>Shall we meet?</p><p>Thursday.</p>"),
    message("c1", BEN, ADA_P, "2026-11-03 09:05:00 UTC", "Yes"),
    message("c2", BEN, CEM_P, "2026-11-04 10:00:00 UTC", "A note nobody answered"),
    message("c2", BEN, CEM_P, "2026-11-04 10:01:00 UTC", "A draft", draft="Yes"),
    message("c3", ("LinkedIn Member", ""), BEN, "2026-11-05 10:00:00 UTC", "Buy now", folder="SPAM"),
]
CONNECTIONS = ('Notes:\n"Some addresses are missing, as the member chose."\n\n'
               "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
               f"Ada,Example,{ADA},ada@example.invalid,Invented Ltd,Engineer,30 Jan 2026\n"
               ",,,,,,31 Jan 2026\n")


def mojibake(text: str) -> str:
    """As Meta writes it: each UTF-8 byte as a character of its own."""
    return text.encode("utf-8").decode("latin-1")


def thread(people, *messages):
    return json.dumps({"participants": [{"name": mojibake(n)} for n in people], "title": mojibake(people[0]),
                       "messages": [{"sender_name": mojibake(sender), "timestamp_ms": ms, **more}
                                    for sender, ms, more in messages]})


def text(content):
    return {"content": mojibake(content)}


DM = thread(["Şule Uydurma", "Ben Sample"],
            ("Şule Uydurma", 1_793_700_000_000, {**text("Görüşürüz 👋"), "reactions": [{"actor": "Ben Sample", "reaction": mojibake("❤")}]}),
            ("Ben Sample", 1_793_700_060_000, text("Liked a message")),
            ("Ben Sample", 1_793_700_120_000, {"content": "You sent an attachment.", "share": {"link": "https://example.invalid/p"}}),
            ("Ben Sample", 1_793_700_180_000, {"photos": [{"uri": "x.jpg"}]}))
GONE = thread(["Instagram User", "Ben Sample"], ("Instagram User", 1_793_800_000_000, text("hi")))
INBOX = "your_instagram_activity/messages/inbox/"


class SocialExportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temporary)
        self.life = self.temporary / "life"
        for name in ("linkedin", "instagram"):
            (self.life / name).mkdir(parents=True)
        (self.life / "me.txt").write_text(f"{ME}\nBen Sample\n")
        self.db = self.temporary / "cfv.sqlite"

    def archive(self, source: str, name: str, members: dict):
        with zipfile.ZipFile(self.life / source / name, "w") as z:
            for member, content in members.items():
                z.writestr(member, content)

    def refresh(self):
        refresh(self.db, self.temporary / "vault", life=self.life)
        return closing(sqlite3.connect(self.db))

    def people(self, conn, source):
        return dict(conn.execute("SELECT alias, name FROM person_alias WHERE source_kind=?", (source,)).fetchall())

    def test_linkedin_messages_and_connections_once(self):
        self.archive("linkedin", "export-1.zip", {"messages.csv": table(MESSAGES[:2])})
        with self.refresh():
            pass
        self.archive("linkedin", "export-2.zip", {"messages.csv": table(MESSAGES), "Connections.csv": CONNECTIONS})
        for _ in range(2):
            with self.refresh() as conn:
                rows = conn.execute("SELECT body, json_extract(payload,'$.from_me'), json_extract(payload,'$.chat'), "
                                    "id FROM event WHERE kind='linkedin' ORDER BY start_utc").fetchall()
                people = self.people(conn, "linkedin")
                linked = conn.execute("SELECT a.alias FROM event_person ep JOIN person_alias a ON a.person_id="
                                      "ep.person_id WHERE ep.event_id=?", (rows[2][3],)).fetchall()
                connections = conn.execute("SELECT title, body, local_date, time_quality, "
                                           "json_extract(payload,'$.email') FROM event "
                                           "WHERE kind='linkedin_connection'").fetchall()
        self.assertEqual([r[:3] for r in rows], [
            ("Shall we meet?\nThursday.", 0, "Ada Example, PhD"), ("Yes", 1, "Ada Example, PhD"),
            ("A note nobody answered", 1, "Cem Invented")])
        self.assertEqual(people, {"linkedin:ada-example": "Ada Example, PhD", "linkedin:cem-invented": "Cem Invented"})
        self.assertEqual(linked, [("linkedin:cem-invented",)])  # an unanswered message still belongs to its person
        self.assertEqual(connections, [("Ada Example", "Engineer · Invented Ltd", "2026-01-30", "day",
                                        "ada@example.invalid")])

    def test_a_newer_export_without_company_and_email_keeps_the_older_ones(self):
        new = f"First Name,Last Name,URL,Connected On\nAda,Example,{ADA},30 Jan 2026\nCem,Invented,{CEM},2 Dec 2026\n"
        self.archive("linkedin", "export-1.zip", {"Connections.csv": CONNECTIONS})
        with self.refresh():
            pass
        self.archive("linkedin", "export-2.zip", {"Connections.csv": new})
        with self.refresh() as conn:
            rows = conn.execute("SELECT title, body, json_extract(payload,'$.email') FROM event "
                                "WHERE kind='linkedin_connection' ORDER BY start_utc").fetchall()
        self.assertEqual(rows, [("Ada Example", "Engineer · Invented Ltd", "ada@example.invalid"),
                                ("Cem Invented", None, None)])

    def test_linkedin_owner_comes_from_the_conversations_when_me_txt_says_nothing(self):
        messages = linkedin.parse_messages(table(MESSAGES))
        self.assertEqual(linkedin._own_alias(messages, set(), []), "linkedin:ben-sample")
        with self.assertRaisesRegex(ValueError, "me.txt"):
            linkedin._own_alias(messages[:2], set(), [])  # one conversation cannot say which of the two is you

    def test_instagram_text_is_decoded_and_each_message_counts_once(self):
        self.archive("instagram", "export-1.zip", {INBOX + "suleuydurma_111/message_1.json": DM})
        with self.refresh():
            pass
        # A later export, after the other side renamed the account: the folder's name changed, its number did not.
        renamed = DM.replace(mojibake("Şule Uydurma"), "Sule U").replace(json.dumps(mojibake("Şule Uydurma"))[1:-1], "Sule U")
        self.archive("instagram", "export-2.zip", {
            INBOX + "suleu_111/message_1.json": renamed,
            "your_instagram_activity/messages/message_requests/instagramuser_222/message_1.json": GONE})
        for _ in range(2):
            with self.refresh() as conn:
                rows = conn.execute("SELECT body, json_extract(payload,'$.from_me'), json_extract(payload,'$.type'), "
                                    "json_extract(payload,'$.reactions[0].reaction') FROM event WHERE kind='instagram' "
                                    "ORDER BY start_utc").fetchall()
                people = self.people(conn, "instagram")
        self.assertEqual(rows, [("Görüşürüz 👋", 0, "text", "❤"), ("[paylaşım] https://example.invalid/p", 1, "share", None),
                                ("[medya]", 1, "media", None), ("hi", 0, "text", None)])
        self.assertEqual(sorted(people), ["instagram:suleu", "instagram:suleuydurma", "instagram:t:222"])

    def test_instagram_handles_shared_by_two_people_stay_apart(self):
        threads = {number: {"folder": f"ali_{number}", "handle": "ali", "participants": {"Ali", "Ben Sample"}}
                   for number in ("1", "2")}
        self.assertEqual(instagram.aliases(threads, "Ben Sample"), {"1": "instagram:ali_1", "2": "instagram:ali_2"})

    def test_unknown_layouts_are_refused_and_the_rest_still_imports(self):
        for bad in (lambda: linkedin.parse_messages("Kimden,Kime\na,b\n"),
                    lambda: linkedin.parse_messages(table([message("c", ADA_P, BEN, "3/11/26 09:00", "x")])),
                    lambda: linkedin.parse_connections("Name,Since\nAda,2026\n"),
                    lambda: instagram.parse_thread('{"threads": []}')):
            with self.assertRaisesRegex(ValueError, "unknown"):
                bad()
        self.archive("linkedin", "export.zip", {"messages.csv": table(MESSAGES)})
        self.archive("instagram", "export.zip", {INBOX + "x_1/message_1.json": '{"threads": []}'})
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.refresh() as conn:
            conn.row_factory = sqlite3.Row
            cards = [source_cards.linkedin(conn, self.life), source_cards.instagram(conn, self.life)]
        self.assertIn("instagram export not imported", errors.getvalue())
        self.assertEqual([(c["status"], c["count"]) for c in cards], [("connected", 3), ("pending", 0)])

    def test_html_export_is_refused(self):
        self.archive("instagram", "export.zip", {INBOX + "x_1/message_1.html": "<html></html>"})
        with self.assertRaisesRegex(ValueError, "JSON, not HTML"):
            instagram.read_exports(self.life / "instagram", set())

    def test_search_finds_the_messages_and_delta_never_lists_them(self):
        (self.temporary / "vault" / "notes").mkdir(parents=True)
        (self.temporary / "vault" / "notes" / "a.md").write_text("# A\n\nplan\n")
        with self.refresh():
            pass
        self.archive("linkedin", "export.zip", {"messages.csv": table(MESSAGES), "Connections.csv": CONNECTIONS})
        self.archive("instagram", "export.zip", {INBOX + "suleuydurma_111/message_1.json": DM})
        with self.refresh() as conn:
            conn.row_factory = sqlite3.Row
            found = record_search.find(conn, "Thursday", "linkedin", "", "", 0)["results"]
            instagram_found = record_search.find(conn, "Görüşürüz", "instagram", "", "", 0)["results"]
        self.assertEqual([(r["kind"], r["sender"]) for r in found], [("linkedin", "Ada Example, PhD")])
        self.assertEqual([r["kind"] for r in instagram_found], ["instagram"])
        with self.refresh() as conn:
            conn.row_factory = sqlite3.Row
            by_company = record_search.find(conn, "Invented Ltd", "linkedin", "", "", 0)["results"]
        self.assertEqual([r["kind"] for r in by_company], ["linkedin_connection"])
        kinds = {c["kind"] for c in delta(self.db, "2000-01-01")["changes"]}
        self.assertFalse(kinds & {"linkedin", "linkedin_connection", "instagram"})


if __name__ == "__main__":
    unittest.main()
