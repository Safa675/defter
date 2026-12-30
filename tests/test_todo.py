"""The todo page: saving in place, outside edits, one commit per sitting, and its place apart from the notes."""
from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from defter import store as brain_store
from defter.site import server as site_server, todo
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.tools.brain import brain_checks as vault_checks
from tests.test_note_editor import _git, _indexed_body, _post
from tests.test_web import dbfile, login, req, running_server, server, store  # noqa: F401

STATIC = Path(todo.__file__).parent / "static"
BODY = "# Todo\n\n## Dated\n- [ ] `2030-01-02`: Call dentist\n- [x] Buy oats\n\n\n\n## Later\n- [ ] Learn chess\n"
FILE = "---\npinned: true\nowner: me\nupdated: 2030-01-01\n---\n\n" + BODY


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    root = tmp_path / "vault"
    todo.file(root).parent.mkdir(parents=True)
    todo.file(root).write_text(FILE, encoding="utf-8")
    (root / "notes/personal/other.md").write_text("---\nupdated: 2030-01-01\n---\n\n# Other\n\nDentist opening hours.\n",
                                                  encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def todo_site(vault, tmp_path, monkeypatch):
    db_path = tmp_path / "cfv.sqlite"
    brain_store.refresh(db_path, vault)
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    monkeypatch.setattr(site_server.todo, "LateCommit", functools.partial(todo.LateCommit, idle=0.5, limit=5))
    site = Store(db_path, Decisions(tmp_path / "decisions.sqlite"), require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(site, tmp_path / "private_state") as port:
        yield port, login(port)[0].getheader("Set-Cookie").split(";", 1)[0], db_path


def _get(port, cookie, path):
    r, data = req(port, "GET", path, headers={"Cookie": cookie})
    return r.status, json.loads(data)


def _commits(vault):
    return int(_git(vault, "rev-list", "--count", "HEAD"))


def _until(done, seconds=5):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def test_a_save_changes_only_what_was_edited(vault):
    now = todo.read(vault)
    assert now["body"] == BODY
    assert todo.read(vault, now["sha256"]) == {"same": True}
    saved = todo.save(vault, BODY.replace("chess", "go"), now["sha256"])
    today = todo.note_editor._today()
    assert todo.file(vault).read_text(encoding="utf-8") == FILE.replace("chess", "go").replace(
        "updated: 2030-01-01", f"updated: {today}")
    assert saved["body"] == BODY.replace("chess", "go")
    assert todo.read(vault, saved["sha256"]) == {"same": True}


def test_a_save_never_overwrites_an_outside_change(vault):
    old = todo.read(vault)["sha256"]
    outside = FILE.replace("- [x] Buy oats\n", "- [x] Buy oats\n- [ ] Added by an agent\n")
    todo.file(vault).write_text(outside, encoding="utf-8")
    with pytest.raises(todo.Refused) as refused:
        todo.save(vault, BODY.replace("chess", "go"), old)
    assert refused.value.code == "changed"
    assert todo.file(vault).read_text(encoding="utf-8") == outside
    assert "Added by an agent" in todo.read(vault, old)["body"]


def test_a_missing_file_is_started_but_a_vanished_one_is_not_replaced(vault):
    known = todo.read(vault)["sha256"]
    todo.file(vault).unlink()
    for call in (lambda: todo.read(vault, known), lambda: todo.save(vault, BODY, known)):
        with pytest.raises(todo.Refused) as refused:
            call()
        assert refused.value.code == "missing"
    assert todo.read(vault) == {"body": "# Todo\n", "sha256": "", "edited": ""}
    todo.save(vault, "# Todo\n\n- [ ] One\n", "")
    assert re.fullmatch(r"---\npinned: true\nupdated: [\d-]{10}\n---\n\n# Todo\n\n- \[ \] One\n",
                        todo.file(vault).read_text(encoding="utf-8"))


def test_a_half_written_file_is_not_shown(vault):
    """Agents' tools empty the file before they fill it again."""
    known = todo.read(vault)["sha256"]
    changed = FILE.replace("chess", "go")

    def rewrite():
        with todo.file(vault).open("w", encoding="utf-8") as f:
            for i in range(0, len(changed), 40):
                f.write(changed[i:i + 40])
                f.flush()
                time.sleep(0.005)

    writer = threading.Thread(target=rewrite)
    writer.start()
    time.sleep(0.01)
    seen = todo.read(vault, known)
    writer.join()
    assert seen["body"] == BODY.replace("chess", "go")


def test_an_open_page_waits_while_the_vault_syncs(vault):
    known = todo.read(vault)["sha256"]
    with vault_checks.vault_lock(), pytest.raises(todo.Refused) as refused:
        todo.read(vault, known)
    assert refused.value.code == "busy"


def test_many_saves_make_one_commit_and_update_the_index(todo_site, vault):
    port, cookie, db_path = todo_site
    before = _commits(vault)
    sha = _get(port, cookie, "/api/todo")[1]["sha256"]
    for n in range(4):
        status, saved = _post(port, "/api/todo", {"body": BODY.replace("chess", f"chess {n}"), "sha256": sha}, cookie)
        assert status == 200
        sha = saved["sha256"]
        assert f"chess {n}" in todo.file(vault).read_text(encoding="utf-8")
    assert _commits(vault) == before
    _until(lambda: _commits(vault) == before + 1)
    assert _git(vault, "status", "--porcelain") == ""
    _until(lambda: "chess 3" in _indexed_body(db_path, "Todo"))
    assert _post(port, "/api/todo", {"body": BODY, "sha256": "0" * 64}, cookie) == (409, {"error": "changed"})
    assert _post(port, "/api/todo", {"body": 5, "sha256": sha}, cookie)[0] == 400


def test_the_commit_waits_for_a_pause_but_not_forever_and_retries():
    runs = []
    late = todo.LateCommit(idle=0.3, limit=0.8)
    start = time.monotonic()
    while not runs:
        late.later(lambda: runs.append(time.monotonic() - start))
        time.sleep(0.05)
    assert 0.6 < runs[0] < 2

    tries = []

    def busy_once():
        tries.append(1)
        if len(tries) == 1:
            raise todo.Refused("busy")

    late = todo.LateCommit(idle=0.1, limit=1)
    late.later(busy_once)
    _until(lambda: len(tries) == 2)

    late = todo.LateCommit(idle=60, limit=60)   # stopping the site does not leave the edit uncommitted
    late.later(lambda: tries.append(1))
    late.run()
    late.run()
    assert len(tries) == 3


def test_the_todo_is_not_among_the_notes_but_search_finds_it(todo_site):
    port, cookie, _db = todo_site
    notes = _get(port, cookie, "/api/notes?source=brain&view=active")[1]
    assert [n["title"] for n in notes["results"]] == ["Other"] and notes["total"] == 1
    assert [n["title"] for n in _get(port, cookie, "/api/notes?source=brain&view=active&q=dentist")[1]["results"]] == ["Other"]
    found = _get(port, cookie, "/api/records?q=chess")[1]["results"]
    assert [(n["title"], n.get("todo")) for n in found] == [("Todo", True)]
    assert _get(port, cookie, f"/api/records/{found[0]['id']}?key={found[0]['key']}")[1]["todo"] is True


def test_the_sample_site_has_no_todo(server, vault, monkeypatch):  # noqa: F811
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    cookie = login(server)[0].getheader("Set-Cookie").split(";", 1)[0]
    assert _get(server, cookie, "/api/todo") == (404, {"error": "missing"})


def test_line_model_and_combining_two_versions():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    done = subprocess.run(["node", str(Path(__file__).with_name("todo_model.js"))], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def test_page_is_wired_and_translated():
    html, js, i18n, app = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "todo.js", "i18n.js", "app.js"))
    assert 'data-tab="todo"' in html and 'id="todo"' in html and "'#todo'" in app
    assert html.index("todo-model.js") < html.index("/static/todo.js")
    used = {f"todo.{k}" for k in re.findall(r"\bt\((?:[^()']*\? )?'([a-z_]+)'", js)}
    used |= {f"todo.{k}" for k in re.findall(r"\bt\([^()]*'[a-z_]+' : '([a-z_]+)'", js)}
    used |= set(re.findall(r'data-i18n[a-z-]*="((?:todo|nav)\.[a-z_]+)"', html))
    assert {"todo.saved", "todo.clash", "todo.done_one", "todo.done_many", "nav.todo"} <= used
    for key in used:
        assert i18n.count(f"'{key}':") == 2, key
