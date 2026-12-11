"""Tests for WhatsApp Web local sync storage, deduplication, and loopback HTTP API."""
from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

SITE_SRC = Path(__file__).resolve().parents[1] / "third_party" / "cfv" / "src" / "site"
if str(SITE_SRC) not in sys.path:
    sys.path.insert(0, str(SITE_SRC))

from cfv_site import auth as authmod  # noqa: E402
from cfv_site.data import Store  # noqa: E402
from cfv_site.decisions import Decisions  # noqa: E402
from cfv_site.server import App, make_handler, wa_sync_token  # noqa: E402

from defter.store import refresh  # noqa: E402
from defter.whatsapp_web import (  # noqa: E402
    WEB_SYNC_FILENAME,
    load_web_messages,
    merge_web_messages,
    normalize_web_message,
    save_web_sync,
    web_sync_status,
)

TZ = dt.timezone(dt.timedelta(hours=3))


def _ts(year: int, month: int, day: int, hour: int, minute: int, second: int = 0) -> int:
    return int(dt.datetime(year, month, day, hour, minute, second, tzinfo=TZ).timestamp())


class WhatsAppWebUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.life = self.tmp / "life"
        for sub in ("whatsapp", "contacts"):
            (self.life / sub).mkdir(parents=True)
        self.db = self.tmp / "cfv.sqlite"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_normalize_filters_noise_and_handles_media_and_revoked(self):
        self.assertIsNone(normalize_web_message({"id": "false_1@broadcast_1", "t": 1700000000, "chat_jid": "status@broadcast", "text": "x"}))
        self.assertIsNone(normalize_web_message({"id": "false_1@newsletter_1", "t": 1700000000, "chat_jid": "123@newsletter", "text": "x"}))
        self.assertIsNone(normalize_web_message({"id": "false_1@lid_1", "t": 1700000000, "chat_jid": "1@lid", "type": "gp2", "text": "joined"}))
        self.assertIsNone(normalize_web_message({"id": "false_1@lid_2", "t": 1700000000, "chat_jid": "1@lid", "type": "call_log", "text": ""}))

        img = normalize_web_message({
            "id": "false_1@lid_3", "t": 1700000000, "chat_jid": "1@lid", "chat": "Mira Test",
            "chat_type": "dm", "from_me": False, "sender": "Mira Test", "phone": "+90 532 000 11 22",
            "type": "image", "text": "",
        })
        self.assertEqual(img["type"], "media")
        self.assertEqual(img["text"], "[fotoğraf]")
        self.assertEqual(img["phone"], "+905320001122")

        rev = normalize_web_message({
            "id": "false_1@lid_4", "t": 1700000001, "chat_jid": "1@lid", "chat": "Mira Test",
            "chat_type": "dm", "from_me": False, "type": "revoked", "text": "",
        })
        self.assertEqual(rev["type"], "deleted")
        self.assertEqual(rev["text"], "[silinmiş mesaj]")

    def test_merge_is_idempotent_and_atomic(self):
        wa_dir = self.life / "whatsapp"
        batch = [
            {"id": "false_1@lid_a", "t": _ts(2026, 11, 2, 9, 16, 12), "chat_jid": "1@lid", "chat": "Mira Test",
             "chat_type": "dm", "from_me": False, "sender": "Mira Test", "type": "chat", "text": "Merhaba"},
            {"id": "true_1@lid_b", "t": _ts(2026, 11, 2, 9, 17, 44), "chat_jid": "1@lid", "chat": "Mira Test",
             "chat_type": "dm", "from_me": True, "type": "chat", "text": "Selam"},
        ]
        r1 = merge_web_messages(wa_dir, batch)
        self.assertEqual((r1["added"], r1["totalStored"], r1["chats"]), (2, 2, 1))
        self.assertEqual((wa_dir / WEB_SYNC_FILENAME).stat().st_mode & 0o777, 0o600)

        r2 = merge_web_messages(wa_dir, batch)
        self.assertEqual((r2["added"], r2["updated"], r2["totalStored"]), (0, 0, 2))
        self.assertEqual(len(load_web_messages(wa_dir)), 2)
        self.assertEqual(web_sync_status(wa_dir)["storedMessages"], 2)

    def test_dedupes_overlapping_manual_export_and_preserves_older_export_messages(self):
        # Manual export has an older 2023 message + two 2026 messages that overlap with WhatsApp Web sync.
        (self.life / "whatsapp" / "WhatsApp Chat with Mira Test.txt").write_text(
            "10/05/23, 14:00 - Mira Test: Eski mesaj 2023\n"
            "02/11/26, 09:16 - Mira Test: Are we still on for Thursday?\n"
            "02/11/26, 09:21 - Ben: <Media omitted>\n",
            encoding="utf-8",
        )
        (self.life / "contacts" / "c.vcf").write_text(
            "BEGIN:VCARD\nVERSION:3.0\nFN:Mira Test\nTEL:+90 532 000 11 22\nUID:mira-1\nEND:VCARD\n",
            encoding="utf-8",
        )
        merge_web_messages(self.life / "whatsapp", [
            {
                "id": "false_1@lid_m1",
                "t": _ts(2026, 11, 2, 9, 16, 37),  # exact seconds vs export's 09:16:00
                "chat_jid": "1@lid",
                "chat": "Mira Test",
                "chat_type": "dm",
                "from_me": False,
                "sender": "Mira Test",
                "phone": "+905320001122",
                "type": "chat",
                "text": "Are we still on for Thursday?",
            },
            {
                "id": "true_1@lid_m2",
                "t": _ts(2026, 11, 2, 9, 21, 9),
                "chat_jid": "1@lid",
                "chat": "Mira Test",
                "chat_type": "dm",
                "from_me": True,
                "type": "image",
                "text": "",
            },
            {
                "id": "false_grp@g.us_m3",
                "t": _ts(2026, 12, 10, 11, 0, 5),
                "chat_jid": "grp@g.us",
                "chat": "Ekip Grubu",
                "chat_type": "group",
                "from_me": False,
                "sender": "Cem",
                "sender_jid": "22@lid",
                "type": "chat",
                "text": "Güncel mesaj",
            },
        ])
        refresh(self.db, self.tmp / "vault", life=self.life)
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute(
                "SELECT title, body, json_extract(payload,'$.from_me'), json_extract(payload,'$.source_tag') "
                "FROM event WHERE kind='whatsapp' ORDER BY start_utc"
            ).fetchall()
            # 1 older export-only + 3 web-sync = 4 total (the 2 overlapping export rows are deduped)
            self.assertEqual(len(rows), 4)
            bodies = [r[1] for r in rows]
            self.assertEqual(bodies, ["Eski mesaj 2023", "Are we still on for Thursday?", "[fotoğraf]", "Güncel mesaj"])
            # Mira Test from WhatsApp Web + older export should link to the same Contacts person via phone JID
            mira_persons = conn.execute(
                "SELECT DISTINCT ep.person_id FROM event_person ep "
                "JOIN event e ON e.id = ep.event_id WHERE e.title = 'Mira Test'"
            ).fetchall()
            self.assertEqual(len(mira_persons), 1)
            contact_pid = conn.execute(
                "SELECT person_id FROM person_alias WHERE source_kind='contacts' AND alias='mira-1'"
            ).fetchone()[0]
            self.assertEqual(mira_persons[0][0], contact_pid)


class WhatsAppWebServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data_root = self.tmp / "private"
        self.life = self.data_root / "life"
        (self.life / "whatsapp").mkdir(parents=True)
        (self.data_root / "processed").mkdir(parents=True)
        self.db = self.data_root / "processed" / "cfv.sqlite"
        refresh(self.db, self.tmp / "vault", life=self.life)

        self.prev_cfv_data = os.environ.get("CFV_DATA")
        os.environ["CFV_DATA"] = str(self.data_root)

        self.auth_dir = self.tmp / "state"
        self.auth = authmod.Auth(self.auth_dir)
        self.pw = "test-sifresi-uzun-ve-sentetik-123"
        self.auth.set_password(self.pw)
        self.store = Store(self.db, Decisions(self.tmp / "decisions.sqlite"), require_synthetic=False)
        self.app = App(self.store, self.auth)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        self.port = self.httpd.server_address[1]
        self.app.origins.add(f"http://127.0.0.1:{self.port}")
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.prev_cfv_data is None:
            os.environ.pop("CFV_DATA", None)
        else:
            os.environ["CFV_DATA"] = self.prev_cfv_data
        shutil.rmtree(self.tmp)

    def _req(self, method: str, path: str, body: bytes = b"", headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def _login_cookie(self) -> str:
        form = urlencode({"password": self.pw}).encode()
        st, hdrs, _ = self._req("POST", "/login", form, {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        self.assertEqual(st, 303)
        cookie_hdr = next(v for k, v in hdrs.items() if k.lower() == "set-cookie")
        return cookie_hdr.split(";", 1)[0]

    def test_pair_sync_status_and_security_guards(self):
        ext_origin = "chrome-extension://abcdefabcdefabcdefabcdefabcdefab"

        # 1. Unauthenticated pair/status/sync rejected
        st, _, _ = self._req("GET", "/api/whatsapp-web/pair", headers={"Origin": ext_origin})
        self.assertEqual(st, 401)
        st, _, _ = self._req("POST", "/api/whatsapp-web/sync", b'{"messages":[]}', {"Origin": ext_origin})
        self.assertEqual(st, 401)

        # 2. Evil cross-site web origin rejected
        cookie = self._login_cookie()
        st, _, _ = self._req("GET", "/api/whatsapp-web/pair", headers={
            "Cookie": cookie, "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(st, 403)

        # 3. Proxied request (X-Real-IP) rejected
        st, _, _ = self._req("GET", "/api/whatsapp-web/pair", headers={
            "Cookie": cookie, "Origin": ext_origin, "X-Real-IP": "203.0.113.10",
        })
        self.assertEqual(st, 403)

        # 4. Logged-in extension auto-pairs cleanly and gets 0600 token
        st, hdrs, raw = self._req("GET", "/api/whatsapp-web/pair", headers={
            "Cookie": cookie, "Origin": ext_origin,
        })
        self.assertEqual(st, 200)
        pair_data = json.loads(raw)
        self.assertTrue(pair_data["ok"])
        tok = pair_data["token"]
        self.assertEqual(tok, wa_sync_token(self.auth_dir, create=False))
        self.assertEqual((self.auth_dir / "whatsapp-sync.token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), ext_origin)

        # 5. OPTIONS preflight for chrome-extension:// succeeds
        st, hdrs, _ = self._req("OPTIONS", "/api/whatsapp-web/sync", headers={"Origin": ext_origin})
        self.assertEqual(st, 204)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), ext_origin)

        # 6. Multi-chunk sync (chunk 1 finalize=False, chunk 2 finalize=True)
        m1 = {"id": "false_1@lid_1", "t": _ts(2026, 12, 9, 10, 0, 1), "chat_jid": "1@lid",
              "chat": "Ece", "chat_type": "dm", "from_me": False, "sender": "Ece", "type": "chat", "text": "Bir"}
        m2 = {"id": "true_1@lid_2", "t": _ts(2026, 12, 9, 10, 1, 2), "chat_jid": "1@lid",
              "chat": "Ece", "chat_type": "dm", "from_me": True, "type": "chat", "text": "İki"}

        st, _, raw = self._req("POST", "/api/whatsapp-web/sync",
                               json.dumps({"messages": [m1], "finalize": False}).encode(),
                               {"Origin": ext_origin, "Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        self.assertEqual(st, 200)
        r1 = json.loads(raw)
        self.assertEqual((r1["added"], r1["finalized"], r1["indexed"]), (1, False, None))

        st, _, raw = self._req("POST", "/api/whatsapp-web/sync",
                               json.dumps({"messages": [m2], "finalize": True}).encode(),
                               {"Origin": ext_origin, "Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        self.assertEqual(st, 200)
        r2 = json.loads(raw)
        self.assertEqual((r2["added"], r2["totalStored"], r2["finalized"]), (1, 2, True))
        self.assertEqual(r2["indexed"]["messages"], 2)

        # 7. Status & Connections reflect the 2 synced messages immediately
        st, _, raw = self._req("GET", "/api/whatsapp-web/status", headers={
            "Origin": ext_origin, "Authorization": f"Bearer {tok}",
        })
        self.assertEqual(st, 200)
        st_data = json.loads(raw)
        self.assertEqual((st_data["storedMessages"], st_data["dbMessages"], st_data["chats"]), (2, 2, 1))

        st, _, raw = self._req("GET", "/api/connections", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        conns = json.loads(raw)
        wa_item = next(it for grp in conns["groups"] for it in grp["items"] if it["id"] == "whatsapp")
        self.assertEqual(wa_item["count"], 2)
        self.assertIn("WhatsApp Web eklentisi", wa_item["detail"])

    def test_sync_and_refresh_keep_delete_journal_without_corruption(self):
        from contextlib import closing
        import sqlite3
        from defter.keep import save_browser_keep
        from defter.whatsapp_web import save_web_sync

        def _assert_clean_delete_db():
            self.assertFalse(Path(str(self.db) + "-wal").exists())
            self.assertFalse(Path(str(self.db) + "-shm").exists())
            with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "delete")
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])

        # 1. save_web_sync must never switch the live DB to WAL mode
        m1 = {"id": "false_1@lid_10", "t": _ts(2026, 12, 11, 14, 23, 0), "chat_jid": "1@lid",
              "chat": "Ece", "chat_type": "dm", "from_me": False, "sender": "Ece", "type": "chat", "text": "Merhaba"}
        save_web_sync(self.db, self.life, [m1], finalize=True)
        _assert_clean_delete_db()

        # 2. save_browser_keep must also keep DELETE mode
        save_browser_keep(self.db, self.life / "keep", [{
            "id": "keep-1",
            "title": "Test Notu",
            "textContent": "İçerik",
            "createdTimestampUsec": 1700000000000000,
        }])
        _assert_clean_delete_db()

        # 3. Even if an external connection flips the DB to WAL, refresh() switches it back safely before os.replace()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower(), "wal")
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('wal_probe', '1')")
            conn.commit()
        refresh(self.db, self.tmp / "vault", life=self.life)
        _assert_clean_delete_db()

        # 4. Concurrent refresh + save_web_sync + live site reads must never corrupt the DB
        errors: list[Exception] = []
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                try:
                    self.store.model()
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)
                    return

        def syncer():
            for i in range(3):
                try:
                    msg = {"id": f"true_1@lid_{20 + i}", "t": _ts(2026, 12, 11, 14, 24, i), "chat_jid": "1@lid",
                           "chat": "Ece", "chat_type": "dm", "from_me": True, "type": "chat", "text": f"Mesaj {i}"}
                    save_web_sync(self.db, self.life, [msg], finalize=True)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)
                    return

        t_read = threading.Thread(target=reader)
        t_sync = threading.Thread(target=syncer)
        t_read.start()
        t_sync.start()
        for _ in range(2):
            refresh(self.db, self.tmp / "vault", life=self.life)
        t_sync.join(timeout=30)
        stop.set()
        t_read.join(timeout=10)

        self.assertEqual(errors, [])
        _assert_clean_delete_db()
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM event WHERE kind='whatsapp'").fetchone()[0]
        self.assertEqual(count, 4)


if __name__ == "__main__":
    unittest.main()
