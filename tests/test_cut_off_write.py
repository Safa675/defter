"""A write that is cut off (restart, power loss) must not leave Defter unreadable, and stopping waits for a save."""

import http.client
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from defter import store as stores
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.site.identity import Identity
from defter.timeline import db
from tests.test_web import dbfile, login, req, running_server  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def cut_off(path: Path, table: str, column: str):
    """Kill a process in the middle of a write that has already reached the file."""
    code = f"""
        import os, signal, sqlite3
        c = sqlite3.connect({str(path)!r}, isolation_level=None)
        c.execute("PRAGMA cache_size = 1")
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TABLE filler (x)")
        c.executemany("INSERT INTO filler VALUES (?)", [("x" * 3000,)] * 300)
        c.execute("UPDATE {table} SET {column} = 'half done'")
        os.kill(os.getpid(), signal.SIGKILL)
    """
    assert subprocess.run([sys.executable, "-c", textwrap.dedent(code)]).returncode == -signal.SIGKILL
    assert path.with_name(path.name + "-journal").stat().st_size
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn, pytest.raises(sqlite3.OperationalError) as e:
        conn.execute("SELECT 1 FROM sqlite_master").fetchone()
    assert e.value.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK


@pytest.fixture
def index(dbfile, tmp_path):  # noqa: F811
    return Path(shutil.copy(dbfile, tmp_path / "cfv.sqlite"))


def titles(path):
    with closing(db.open_ro(path)) as conn:
        return conn.execute("SELECT id, title FROM event ORDER BY id").fetchall()


def test_a_read_undoes_a_cut_off_write(index):
    before = titles(index)
    cut_off(index, "event", "title")
    assert titles(index) == before
    assert not index.with_name(index.name + "-journal").exists()


def test_many_reads_at_once_undo_it_once(index):
    before = titles(index)
    cut_off(index, "event", "title")
    got = []
    threads = [threading.Thread(target=lambda: got.append(titles(index))) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == [before] * 12


def test_other_errors_are_not_hidden(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.open_ro(tmp_path / "missing.sqlite")
    assert not (tmp_path / "missing.sqlite").exists()
    (tmp_path / "text.sqlite").write_text("not a database " * 100)
    with pytest.raises(sqlite3.DatabaseError):
        db.open_ro(tmp_path / "text.sqlite")


def test_a_write_in_progress_is_left_alone(index):
    before = titles(index)
    with closing(sqlite3.connect(index, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE event SET title = 'new' WHERE id = ?", before[0][:1])
        assert titles(index) == before                 # still in the writer's memory: the old state is readable
        writer.execute("PRAGMA cache_size = 1")
        writer.execute("UPDATE event SET title = 'new'")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            db.open_ro(index, timeout=0.1)             # partly in the file: a reader waits, and undoes nothing
        writer.execute("COMMIT")
    assert {t for _, t in titles(index)} == {"new"}


def test_the_site_and_the_refresh_go_on_after_it(index, tmp_path):
    with running_server(Store(index, Decisions(tmp_path / "decisions.sqlite")), tmp_path) as port:
        cookie = login(port)[0].getheader("Set-Cookie").split(";", 1)[0]
        cut_off(index, "event", "title")
        for page in ("/api/meta", "/api/people"):
            assert req(port, "GET", page, headers={"Cookie": cookie})[0].status == 200
    before = titles(index)
    cut_off(index, "event", "title")
    (tmp_path / "vault").mkdir()
    stores.refresh(index, tmp_path / "vault")
    assert set(before) <= set(titles(index))
    assert not index.with_name(index.name + "-journal").exists()


def test_decisions_and_person_ids_do_not_read_as_empty(tmp_path):
    decisions = Decisions(tmp_path / "decisions.sqlite")
    decisions.add(("contacts", "a"), ("whatsapp", "b"), "same")
    cut_off(decisions.path, "decision", "note")
    assert len(decisions.all()) == 1
    people = Identity(tmp_path / "people.sqlite")
    people.assign([[("contacts", "a")]])
    homes = people.homes()
    cut_off(people.path, "links", "uid")
    assert homes and people.homes() == homes


def test_the_decision_check_reads_after_it_too(index, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "defter/tools/brain"))
    import brain_decisions
    before = brain_decisions.commits_and_mail(index, "2020-01-01")
    cut_off(index, "event", "title")
    assert brain_decisions.commits_and_mail(index, "2020-01-01") == before


SLOW_SAVE = """
import sys, time
from pathlib import Path
from defter.site import auth, server
def revoke(self, token):
    Path(sys.argv[1], "started").touch()
    time.sleep(1.5)
    Path(sys.argv[1], "saved").touch()
auth.Auth.revoke = revoke
server.serve("127.0.0.1", int(sys.argv[2]))
"""


def wait_for(check):
    end = time.monotonic() + 15
    while not check():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_stopping_waits_for_a_save_and_refuses_new_ones(index, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    env = {**os.environ, "CFV_DB": str(index), "CFV_DATA": str(tmp_path / "data"), "CFV_SITE_STATE": str(tmp_path / "state"),
           "CFV_SITE_PORT": str(port), "CFV_SITE_ORIGINS": origin["Origin"], "BRAIN_REPO": str(tmp_path / "vault")}
    site = subprocess.Popen([sys.executable, "-c", SLOW_SAVE, str(tmp_path), str(port)], cwd=ROOT, env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        wait_for(lambda: "http://" in site.stderr.readline())
        first, second = (http.client.HTTPConnection("127.0.0.1", port, timeout=10) for _ in range(2))
        second.request("GET", "/robots.txt")   # opened before the stop, so it is still connected during it
        second.getresponse().read()
        first.request("POST", "/logout", headers=origin)
        wait_for((tmp_path / "started").exists)
        site.send_signal(signal.SIGTERM)
        time.sleep(0.2)
        site.send_signal(signal.SIGTERM)       # systemd and uv both send it
        second.request("POST", "/logout", headers=origin)
        assert second.getresponse().status == 503
        assert not (tmp_path / "saved").exists() and site.poll() is None
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2)
        assert first.getresponse().status == 303 and (tmp_path / "saved").exists()
        assert site.wait(10) == 0
    finally:
        site.kill()
        site.stderr.close()
