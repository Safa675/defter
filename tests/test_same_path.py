"""One file is one source, however its path was spelled when it was imported (made-up accounts and mails)."""
import json
import sqlite3
from contextlib import closing

import pytest

from defter.store import refresh
from defter.timeline import db
from defter.timeline.sources import gmail

ACCOUNTS = ("ada@example.invalid", "work@example.invalid")


@pytest.fixture
def life(tmp_path):
    folder = tmp_path / "data" / "private" / "life"
    for account in ACCOUNTS:
        box = folder / "gmail" / account
        box.mkdir(parents=True)
        (box / "messages.jsonl").write_text("".join(json.dumps({
            "id": f"{account[:3]}-{n}", "time": f"2026-03-0{n}T09:00:00+00:00", "subject": f"Mail {n}",
            "from": "Can Demirok <can@example.invalid>", "to": account, "labels": ["INBOX"], "snippet": "Hello",
        }) + "\n" for n in (1, 2, 3)))
    return folder


def mails(conn):
    return conn.execute("SELECT count(*), count(DISTINCT external_id) FROM event WHERE kind='email'").fetchone()


@pytest.mark.parametrize("first, then", [("elsewhere", "data"), ("data", "elsewhere"), ("data/private", "data"),
                                         ("data", "data/private")])
def test_another_data_folder_does_not_double_the_mail(life, tmp_path, monkeypatch, first, then):
    path = tmp_path / "cfv.sqlite"
    db.init_db(path)
    with closing(db.connect(path)) as conn, conn:
        for base in (first, then, then):
            monkeypatch.setenv("CFV_DATA", str(tmp_path / base))
            gmail.ingest(conn, life / "gmail")
            assert mails(conn) == (6, 6)  # both accounts, each mail once
        assert conn.execute("SELECT count(*) FROM source WHERE kind='gmail'").fetchone() == (2,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_refresh_cleans_up_a_database_that_is_already_doubled(life, tmp_path, monkeypatch):
    vault, path = tmp_path / "vault", tmp_path / "cfv.sqlite"
    vault.mkdir()
    monkeypatch.setenv("CFV_DATA", str(tmp_path / "data"))
    refresh(path, vault, life=life)
    with closing(sqlite3.connect(path)) as conn, conn:  # what the old import left behind
        for sid, raw in conn.execute("SELECT id, raw_path FROM source WHERE kind='gmail'").fetchall():
            old = conn.execute("INSERT INTO source (kind, raw_path, imported_at, importer) VALUES ('gmail', ?, 'x', 'x')",
                               (str(tmp_path / "data" / raw),)).lastrowid
            conn.execute("INSERT INTO event (source_id, external_id, kind, start_utc, local_date, title) "
                         "SELECT ?, external_id, kind, start_utc, local_date, title FROM event WHERE source_id=?", (old, sid))
        assert mails(conn) == (12, 6)
    refresh(path, vault, life=life)
    with closing(sqlite3.connect(path)) as conn:
        assert mails(conn) == (6, 6)
