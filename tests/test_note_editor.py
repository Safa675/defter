"""Frontend note editing, pinning, task toggling, note creation, and Keep cleanup."""
from __future__ import annotations

import fcntl
import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import pytest

from defter import keep, store as brain_store
from defter.site import connections, note_editor
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.timeline import db as cdb
from tests.test_web import login, req, running_server, server, store, dbfile  # noqa: F401

STATIC = Path(note_editor.__file__).parent / "static"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _init_vault(root: Path) -> Path:
    (root / "notes/personal/lists").mkdir(parents=True)
    (root / "distillations/2026").mkdir(parents=True)
    (root / "files").mkdir(parents=True)
    (root / "notes/personal/lists/daily-life.md").write_text(
        "---\npinned: true\nupdated: 2026-12-26\n---\n\n# Daily Life\n\n"
        "## Today\n- [ ] Call dentist\n- [x] Buy oats\n\n```\n- [ ] Not a task\n```\n",
        encoding="utf-8",
    )
    (root / "notes/personal/newer.md").write_text(
        "---\nupdated: 2026-12-28\n---\n\n# Newer Note\n\nBody text.\n",
        encoding="utf-8",
    )
    (root / "distillations/2026/2026-12-28-safa-item-abcdef1234.md").write_text(
        "---\nid: abcdef1234\ndate: 2026-12-28\ntitle: Filed fact\nkind: fact\ntopic: safa\n---\n\n# Filed fact\n\nText.\n",
        encoding="utf-8",
    )
    (root / "files/asset.md").write_text("# Asset Card\n\nRead-only card.\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def note_site(tmp_path, monkeypatch):
    vault = _init_vault(tmp_path / "vault")
    db_path = tmp_path / "cfv.sqlite"
    brain_store.refresh(db_path, vault)
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    site = Store(db_path, Decisions(tmp_path / "decisions.sqlite"), require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(site, tmp_path / "private_state") as port:
        cookie = login(port)[0].getheader("Set-Cookie").split(";", 1)[0]
        yield port, cookie, vault, db_path


def _post(port, path, body, cookie):
    r, data = req(port, "POST", path, json.dumps(body), {
        "Cookie": cookie, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
    return r.status, json.loads(data)


def _notes(port, cookie, query=""):
    return json.loads(req(port, "GET", f"/api/notes?source=brain&view=active&q={query}", headers={"Cookie": cookie})[1])["results"]


def _open(port, cookie, rec):
    r, data = req(port, "GET", f"/api/records/{rec['id']}?key={rec['key']}", headers={"Cookie": cookie})
    assert r.status == 200
    return json.loads(data)


def _task(html, text):
    """The (index, key) that the page holds for a checkbox, as records.js sends them."""
    index, key = re.search(r'data-task-index="(\d+)" data-task-key="([0-9a-f]+)"[^>]*><span class="md-task-text">'
                           + re.escape(text), html).groups()
    return {"task_index": int(index), "task_key": key}


def _indexed_body(db_path, title):
    with closing(cdb.open_ro(db_path)) as conn:
        return conn.execute("SELECT body FROM event WHERE kind='brain_note' AND title=?", (title,)).fetchone()[0]


def test_pinned_note_ranks_first_ahead_of_newer_notes(note_site):
    port, cookie, _vault, _db = note_site
    status, raw = req(port, "GET", "/api/notes?source=brain&view=active", headers={"Cookie": cookie})
    assert status.status == 200
    items = json.loads(raw)["results"]
    assert [it["title"] for it in items] == ["Daily Life", "Newer Note"]
    assert items[0]["pinned"] is True
    assert not items[1].get("pinned")


def test_edit_save_conflict_pin_and_fts_update(note_site):
    port, cookie, vault, db_path = note_site
    items = json.loads(req(port, "GET", "/api/notes?source=brain&view=active", headers={"Cookie": cookie})[1])["results"]
    daily, newer = items[0], items[1]

    # Reading an editable note marks it editable and renders interactive checkboxes.
    detail = json.loads(req(port, "GET", f"/api/records/{daily['id']}?key={daily['key']}", headers={"Cookie": cookie})[1])
    assert detail["editable"] is True
    assert 'data-task-index="0"' in detail["html"]
    assert 'data-task-index="1"' in detail["html"]
    assert 'data-task-index="2"' not in detail["html"]  # fenced code block ignored

    # Fetch unchunked disk source for editing.
    src = json.loads(req(port, "GET", f"/api/notes/source?id={daily['id']}&key={daily['key']}", headers={"Cookie": cookie})[1])
    assert src["pinned"] is True
    assert "- [ ] Call dentist" in src["body"]

    # Save edited body + keep pinned.
    new_body = "# Daily Life\n\n## Today\n- [ ] Call dentist\n- [x] Buy oats\n- [ ] Check marmalade\n"
    code, saved = _post(port, "/api/notes/save", {
        "id": daily["id"], "key": daily["key"], "body": new_body, "pinned": True, "sha256": src["sha256"],
    }, cookie)
    assert code == 200
    assert saved["pinned"] is True and "Check marmalade" in saved["html"]
    assert "pinned: true" in (vault / "notes/personal/lists/daily-life.md").read_text(encoding="utf-8")
    assert _git(vault, "status", "--porcelain") == ""

    # FTS updated live immediately.
    hits = json.loads(req(port, "GET", "/api/notes?source=brain&view=active&q=marmalade", headers={"Cookie": cookie})[1])["results"]
    assert [h["title"] for h in hits] == ["Daily Life"]

    # Stale sha256 is refused with 409 changed.
    code, err = _post(port, "/api/notes/save", {
        "id": daily["id"], "key": daily["key"], "body": "# Daily Life\n\nOverwrite\n", "pinned": True, "sha256": src["sha256"],
    }, cookie)
    assert code == 409 and err == {"error": "changed"}

    # Unpinning drops Daily Life below Newer Note if Newer Note is pinned, or wait both have today's date so test pin toggle on Newer Note.
    newer_src = json.loads(req(port, "GET", f"/api/notes/source?id={newer['id']}&key={newer['key']}", headers={"Cookie": cookie})[1])
    assert _post(port, "/api/notes/save", {
        "id": daily["id"], "key": daily["key"], "body": new_body, "pinned": False, "sha256": saved["sha256"],
    }, cookie)[0] == 200
    assert _post(port, "/api/notes/save", {
        "id": newer["id"], "key": newer["key"], "body": newer_src["body"], "pinned": True, "sha256": newer_src["sha256"],
    }, cookie)[0] == 200
    reordered = json.loads(req(port, "GET", "/api/notes?source=brain&view=active", headers={"Cookie": cookie})[1])["results"]
    assert reordered[0]["title"] == "Newer Note" and reordered[0]["pinned"] is True


def test_toggle_task_flips_checkbox_on_disk_and_ignores_code_fence(note_site):
    port, cookie, vault, _db = note_site
    daily = json.loads(req(port, "GET", "/api/notes?source=brain&view=active", headers={"Cookie": cookie})[1])["results"][0]

    code, updated = _post(port, "/api/notes/toggle-task", {
        "id": daily["id"], "key": daily["key"], "checked": True, **_task(_open(port, cookie, daily)["html"], "Call dentist"),
    }, cookie)
    assert code == 200
    disk = (vault / "notes/personal/lists/daily-life.md").read_text(encoding="utf-8")
    assert "- [x] Call dentist" in disk
    assert "```\n- [ ] Not a task\n```" in disk
    assert "md-task-done" in updated["html"]
    assert _git(vault, "status", "--porcelain") == ""


def test_opening_a_note_shows_and_indexes_an_edit_made_outside_the_site(note_site):
    port, cookie, vault, db_path = note_site
    path = vault / "notes/personal/lists/daily-life.md"
    daily = _notes(port, cookie)[0]
    untouched = db_path.stat().st_mtime_ns
    _open(port, cookie, daily)
    assert db_path.stat().st_mtime_ns == untouched  # a current copy is not written again

    text = path.read_text(encoding="utf-8").replace("- [ ] Call dentist\n", "- [ ] Call dentist\n- [ ] Buy marmalade\n")
    path.write_text(text.replace("pinned: true\n", ""), encoding="utf-8")
    assert _notes(port, cookie, "marmalade") == []
    opened = _open(port, cookie, daily)
    assert "Buy marmalade" in opened["html"] and opened["editable"] is True and not opened.get("pinned")
    assert opened["day"] == "2026-12-26"
    assert [n["title"] for n in _notes(port, cookie, "marmalade")] == ["Daily Life"]
    assert [n["title"] for n in _notes(port, cookie)] == ["Newer Note", "Daily Life"]
    assert "Buy marmalade" in path.read_text(encoding="utf-8")  # opening only reads the file
    assert _git(vault, "log", "--oneline").count("\n") == 0

    # A refresh stores exactly what the opening stored.
    body = _indexed_body(db_path, "Daily Life")
    brain_store.refresh(db_path, vault)
    assert _indexed_body(db_path, "Daily Life") == body


def test_opening_a_note_during_a_refresh_does_not_wait_for_it(note_site):
    port, cookie, vault, db_path = note_site
    path = vault / "notes/personal/newer.md"
    newer = next(n for n in _notes(port, cookie) if n["title"] == "Newer Note")
    path.write_text(path.read_text(encoding="utf-8") + "\nAdded outside.\n", encoding="utf-8")
    with open(db_path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start = time.monotonic()
        assert "Added outside." in _open(port, cookie, newer)["html"]
        assert time.monotonic() - start < 5
        assert "Added outside." not in _indexed_body(db_path, "Newer Note")
    _open(port, cookie, newer)
    assert "Added outside." in _indexed_body(db_path, "Newer Note")


def test_writing_during_a_refresh_saves_at_once_and_a_new_note_is_refused_whole(note_site, monkeypatch):
    port, cookie, vault, db_path = note_site
    daily = next(n for n in _notes(port, cookie) if n["title"] == "Daily Life")
    monkeypatch.setattr(note_editor, "CREATE_WAIT", 0)
    with open(db_path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        task = _task(_open(port, cookie, daily)["html"], "Call dentist")
        start = time.monotonic()
        code, fresh = _post(port, "/api/notes/toggle-task", {
            "id": daily["id"], "key": daily["key"], **task, "checked": True}, cookie)
        assert (code, time.monotonic() - start < 6) == (200, True)
        assert "checked" in fresh["html"].split("Call dentist")[0].rsplit("<li", 1)[1]
        assert _post(port, "/api/notes/create", {"title": "Too early"}, cookie) == (409, {"error": "busy"})
    assert "- [x] Call dentist" in (vault / "notes/personal/lists/daily-life.md").read_text(encoding="utf-8")
    assert not (vault / "notes/personal/lists/too-early.md").exists()
    assert _git(vault, "status", "--porcelain") == ""
    assert "- [ ] Call dentist" in _indexed_body(db_path, "Daily Life")
    _open(port, cookie, daily)
    assert "- [x] Call dentist" in _indexed_body(db_path, "Daily Life")


def test_a_removed_or_emptied_note_still_opens_from_its_copy(note_site):
    port, cookie, vault, _db = note_site
    path = vault / "notes/personal/newer.md"
    newer = next(n for n in _notes(port, cookie) if n["title"] == "Newer Note")
    path.write_text("---\nupdated: 2026-12-28\n---\n\n", encoding="utf-8")
    assert "Body text." in _open(port, cookie, newer)["html"]
    path.unlink()
    gone = _open(port, cookie, newer)
    assert "Body text." in gone["html"] and not gone.get("editable")


def test_tick_follows_the_item_and_refuses_when_it_is_gone(note_site):
    port, cookie, vault, _db = note_site
    path = vault / "notes/personal/lists/daily-life.md"
    daily = _notes(port, cookie)[0]
    seen = _task(_open(port, cookie, daily)["html"], "Call dentist")
    assert seen["task_index"] == 0
    tick = {"id": daily["id"], "key": daily["key"], "checked": True, **seen}

    # Somebody adds an item above it: position 0 is now another task.
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("- [ ] Call dentist", "- [ ] Email the bank\n- [ ] Call dentist"), encoding="utf-8")
    code, updated = _post(port, "/api/notes/toggle-task", tick, cookie)
    assert code == 200
    disk = path.read_text(encoding="utf-8")
    assert "- [ ] Email the bank\n- [x] Call dentist\n" in disk
    assert "Email the bank" in updated["html"]

    # The item is reworded, or its text stands twice somewhere else: nothing is written.
    for now in ("- [ ] Call the vet", "- [ ] Call the vet\n- [ ] Call dentist\n- [ ] Call dentist"):
        changed = original.replace("- [ ] Call dentist", now)
        path.write_text(changed, encoding="utf-8")
        assert _post(port, "/api/notes/toggle-task", tick, cookie) == (409, {"error": "changed"})
        assert path.read_text(encoding="utf-8") == changed

    # A page from before this check sends no key.
    old = {name: value for name, value in tick.items() if name != "task_key"}
    assert _post(port, "/api/notes/toggle-task", old, cookie)[0] == 400
    assert path.read_text(encoding="utf-8") == changed


def test_create_note_writes_commits_and_indexes_immediately(note_site):
    port, cookie, vault, _db = note_site
    code, created = _post(port, "/api/notes/create", {
        "title": "Haftalık Alışveriş",
        "body": "- [ ] Yulaf\n- [ ] Tavuk göğsü\n",
        "pinned": False,
    }, cookie)
    assert code == 200
    assert created["title"] == "Haftalık Alışveriş"
    assert created["editable"] is True
    assert (vault / "notes/personal/lists/haftalik-alisveris.md").is_file()
    assert _git(vault, "status", "--porcelain") == ""

    hits = json.loads(req(port, "GET", "/api/notes?source=brain&view=active&q=yulaf", headers={"Cookie": cookie})[1])["results"]
    assert [h["title"] for h in hits] == ["Haftalık Alışveriş"]


def test_readonly_distillations_files_and_synthetic_are_not_editable(note_site, server, monkeypatch):  # noqa: F811
    port, cookie, vault, _db = note_site
    dist = json.loads(req(port, "GET", "/api/notes?source=brain&view=log", headers={"Cookie": cookie})[1])["results"][0]
    card = json.loads(req(port, "GET", "/api/notes?source=brain&view=files", headers={"Cookie": cookie})[1])["results"][0]
    for rec in (dist, card):
        detail = json.loads(req(port, "GET", f"/api/records/{rec['id']}?key={rec['key']}", headers={"Cookie": cookie})[1])
        assert not detail.get("editable")
        assert req(port, "GET", f"/api/notes/source?id={rec['id']}&key={rec['key']}", headers={"Cookie": cookie})[0].status == 404
        assert _post(port, "/api/notes/save", {"id": rec["id"], "key": rec["key"], "body": "hack"}, cookie)[0] == 409

    # Synthetic demo site refuses all note writes even if BRAIN_REPO is set.
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    syn_cookie = login(server)[0].getheader("Set-Cookie").split(";", 1)[0]
    assert _post(server, "/api/notes/create", {"title": "Nope", "body": "x"}, syn_cookie)[0] == 404


def test_keep_removed_when_snapshot_deleted_and_absent_from_connections(tmp_path):
    db_path = cdb.init_db(tmp_path / "k.sqlite")
    keep_dir = tmp_path / "life/keep"
    keep.save_takeout(keep_dir, [{"id": "k1", "title": "Old", "textContent": "Ancient"}])
    with closing(cdb.connect(db_path)) as conn, conn:
        assert keep.ingest_keep(conn, keep_dir) == 1
        assert conn.execute("SELECT count(*) FROM event WHERE kind='keep_note'").fetchone()[0] == 1
    (keep_dir / "takeout.json").unlink()
    with closing(cdb.connect(db_path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        assert keep.ingest_keep(conn, keep_dir) is None
        assert conn.execute("SELECT count(*) FROM event WHERE kind='keep_note'").fetchone()[0] == 0
        ov = connections.overview(conn, db_path=db_path, life_dir=tmp_path / "life", vault=None)
        ids = {it["id"] for g in ov["groups"] for it in g["items"]}
        assert "keep" not in ids


def test_frontend_notes_editor_i18n_and_keep_removal():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "records.js").read_text(encoding="utf-8")
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    assert "Google Keep" not in html and 'value="archive"' not in html
    assert "style=" not in js
    keys = set(re.findall(r"'(notes\.[a-z_.]+)':", i18n))
    used = set(re.findall(r"['\"](notes\.[a-z_.]+[a-z_])['\"]", js + html))
    assert used <= keys, sorted(used - keys)
    for k in used:
        assert i18n.count(f"'{k}':") == 2, k
