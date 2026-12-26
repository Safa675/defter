"""The Brain tab's lists of corrections and decisions over HTTP. The vault and every note in it are made up."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from defter.site import brain_checks
from defter.site.data import Store
from defter.site.decisions import Decisions
from defter.timeline import db
from defter.tools.brain import brain_facts
from tests.test_brain_facts import LEASE, answering, fix_rent, git, record, run, vault  # noqa: F401
from tests.test_web import dbfile, login, req, running_server, server, store  # noqa: F401

STATIC = Path(brain_checks.__file__).parent / "static"


def index(notes: list[tuple[int, str]]) -> sqlite3.Connection:
    """The part of the timeline that knows the notes."""
    conn = sqlite3.connect(":memory:")
    conn.executescript("""CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT, raw_path TEXT);
        CREATE TABLE event (id INTEGER PRIMARY KEY, source_id INTEGER, external_id TEXT, kind TEXT, start_utc TEXT,
                            local_date TEXT, title TEXT, payload TEXT);
        INSERT INTO source VALUES (1, 'brain', 'vault');""")
    for i, path in notes:
        conn.execute("INSERT INTO event VALUES (?,1,?,'brain_note','2031-01-01T00:00:00Z','2031-01-01',?,?)",
                     (i, f"note:{path}", path, json.dumps({"note_path": path})))
    return conn


def test_corrections_are_listed_with_links_to_their_pages(vault):  # noqa: F811
    run(vault, answering(fix_rent))
    source = brain_checks.checks.load(vault, "facts")["entries"][0]["winner"]["path"]
    conn = index([(7, "studio"), (9, source.removesuffix(".md"))])
    data = brain_checks.read_facts(vault, conn)
    assert data["editable"] is True and data["last_run"] == "2031-04-01"
    [entry] = data["entries"]
    assert (entry["state"], entry["fact_en"], entry["fact_tr"]) == ("corrected", "studio rent", "atölye kirası")
    assert {(e["old"], e["new"]) for e in entry["edits"]} == {("8,500 TL", "9,200 TL")}
    links = {e["path"]: e["link"] for e in entry["edits"]}
    assert re.fullmatch(r"#notes/7/[a-f0-9]{24}", links["notes/studio.md"])
    assert links["notes/budget.md"] is None  # not indexed: shown without a link
    assert entry["winner"]["link"].startswith("#notes/9/")


@pytest.fixture
def private(vault, tmp_path, monkeypatch):  # noqa: F811
    """A site that is allowed to open its vault: an empty database without the made-up mark."""
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    site = Store(db.init_db(tmp_path / "test.sqlite"), Decisions(tmp_path / "decisions.sqlite"),
                 require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(site, tmp_path) as port:
        yield port


def post(port, path, body, cookie):
    r, data = req(port, "POST", path, json.dumps(body), {
        "Cookie": cookie, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
    return r.status, json.loads(data)


def signed_in(port):
    return login(port)[0].getheader("Set-Cookie").split(";", 1)[0]


def test_undo_over_http(vault, private, monkeypatch):  # noqa: F811
    server, cookie = private, signed_in(private)
    assert req(server, "GET", "/api/brain/corrections")[0].status == 401
    run(vault, answering(fix_rent))
    [entry] = json.loads(req(server, "GET", "/api/brain/corrections", headers={"Cookie": cookie})[1])["entries"]
    before = git(vault, "rev-parse", "HEAD")
    body = json.dumps({"id": entry["id"]})
    no_origin = req(server, "POST", "/api/brain/corrections/undo", body, {"Cookie": cookie, "Content-Type": "application/json"})
    assert no_origin[0].status == 403 and git(vault, "rev-parse", "HEAD") == before
    # A refusal names its reason, so that the page can say it.
    with monkeypatch.context() as m:
        m.setattr(brain_facts.checks, "host", lambda: "another-machine")
        assert post(server, "/api/brain/corrections/undo", {"id": entry["id"]}, cookie) == (409, {"error": "mirror"})
    assert post(server, "/api/brain/corrections/undo", {"id": entry["id"]}, cookie) == (200, {"ok": True})
    assert LEASE in (vault / "notes/studio.md").read_text()
    [entry] = json.loads(req(server, "GET", "/api/brain/corrections", headers={"Cookie": cookie})[1])["entries"]
    assert (entry["state"], entry["undone"]) == ("undone", "2031-04-01")
    assert post(server, "/api/brain/corrections/undo", {"id": entry["id"]}, cookie) == (409, {"error": "missing"})


def test_made_up_site_never_opens_the_vault(server, vault, monkeypatch):  # noqa: F811
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    run(vault, answering(fix_rent))
    cookie = signed_in(server)
    assert json.loads(req(server, "GET", "/api/brain/corrections", headers={"Cookie": cookie})[1])["entries"] == []
    assert post(server, "/api/brain/corrections/undo", {"id": "x"}, cookie)[0] == 404
    assert "9,200" in (vault / "notes/studio.md").read_text()


def test_page_has_the_list_in_both_languages():
    html, script, i18n, app = ((STATIC / n).read_text(encoding="utf-8")
                               for n in ("index.html", "brain-checks.js", "i18n.js", "app.js"))
    names = re.findall(r'data-brain-check="(\w+)"', html)
    assert names and re.search(r"BRAIN_CHECK_HASH = /\^#notes\\/\(([\w|]+)\)\$/", app)[1].split("|") == names
    assert "/static/brain-checks.js" in html and "style=" not in script
    keys = set(re.findall(r"'(checks\.[a-z_.]+)':", i18n))
    assert set(re.findall(r"['\"](checks\.[a-z_.]+[a-z_])['\"]", script + html)) <= keys
    for key in keys:
        assert i18n.count(f"'{key}':") == 2, key
