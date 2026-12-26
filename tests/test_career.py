import json
import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from defter import applications
from defter.site import career

TODAY = date(2027, 1, 20)
STATIC = Path(career.__file__).parent / "static"
HEADER = "date,company,role,type,status,channel,mail,note\n"


def vault(tmp_path, applications="", courses="", info=None):
    folder = tmp_path / career.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "applications.csv").write_text(HEADER + applications, encoding="utf-8")
    if courses:
        (folder / "courses.csv").write_text("term,code,name_en,name_tr,ects,grade\n" + courses, encoding="utf-8")
    (folder / "career.json").write_text(json.dumps(info or {}), encoding="utf-8")
    return tmp_path


def mailbox(*mails):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT, raw_path TEXT);
        CREATE TABLE event (id INTEGER PRIMARY KEY, source_id INTEGER, external_id TEXT, kind TEXT, start_utc TEXT,
                            local_date TEXT, title TEXT, body TEXT, payload TEXT);
        INSERT INTO source VALUES (1, 'gmail', 'mail');""")
    for i, (day, sender, title, body, *direction) in enumerate(mails, 1):
        conn.execute("INSERT INTO event VALUES (?,1,?,'email',?,?,?,?,?)", (
            i, f"m{i}", f"{day}T10:00:00Z", day, title, body,
            json.dumps({"from": sender, "to": "me@example.com", "direction": direction[0] if direction else "in"})))
    return conn


def load(root, *mails, today=TODAY, **more):
    return career.finish(career.add_automatic(career.read(root), mailbox(*mails), root, today, **more), today)


def filed(root, ident, day, title, topic="career", kind="event"):
    folder = root / "distillations" / day[:4]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{ident}.md").write_text(f'---\ntitle: "{title}"\nkind: {kind}\ntopic: {topic}\ndate: {day}\nid: {ident}\n---\n\nText.\n',
                                        encoding="utf-8")


def test_missing_ledger_is_empty_and_bad_rows_fail(tmp_path):
    data = career.read(tmp_path)
    assert data["applications"] == [] and data["education"] is None and data["path"] == []
    for bad in ("2027-13-01,Acme,Intern,job,applied,,acme,\n", "2027-01-01,Acme,Intern,job,maybe,,acme,\n",
                "2027-01-01,,Intern,job,applied,,acme,\n"):
        with pytest.raises(ValueError):
            career.read(vault(tmp_path, bad))
    with pytest.raises(ValueError):
        career.read(vault(tmp_path, info={"path": [{"start": "May 2026"}]}))


def test_mail_moves_a_lagging_status_forward_only(tmp_path):
    root = vault(tmp_path, "2027-01-02,Acme,Intern,internship,draft,,acme,\n"
                           "2027-01-02,Beta,Intern,internship,applied,,beta,\n"
                           "2027-01-02,Gamma,Intern,internship,applied,,gamma,\n"
                           "2027-01-02,Delta,Intern,internship,offer,,delta,\n")
    data = load(root,
                ("2027-01-03", "Acme <jobs@acme.test>", "Thanks for applying to Acme", ""),
                ("2027-01-04", "Beta <jobs@beta.test>", "Application update", "We regret to inform you"),
                ("2027-01-05", "Gamma <jobs@gamma.test>", "Video Mülakat Aşaması", ""),
                ("2027-01-06", "Delta <jobs@delta.test>", "Thank you for your application", ""),
                ("2027-01-07", "me <me@example.com>", "Re: gamma", "Unfortunately I am late", "out"))
    got = {a["company"]: (a["status"], bool(a["status_auto"])) for a in data["applications"]}
    assert got == {"Acme": ("applied", True), "Beta": ("rejected", True),
                   "Gamma": ("in_process", True), "Delta": ("offer", False)}
    gamma = next(a for a in data["applications"] if a["company"] == "Gamma")
    assert gamma["last_mail"]["date"] == gamma["last"] == "2027-01-07" and gamma["days"] == 13
    assert re.fullmatch(r"#records/5/[a-f0-9]{24}", gamma["last_mail"]["href"])


def test_second_application_does_not_inherit_the_first_rejection(tmp_path):
    root = vault(tmp_path, "2026-01-02,Acme,Intern,internship,applied,,acme,\n"
                           "2027-01-10,Acme,Analyst,job,applied,,acme,\n")
    rejection = ("2026-02-01", "Acme <jobs@acme.test>", "Update", "you were not selected")
    new, old = load(root, rejection, rejection)["applications"]
    assert (new["status"], new["last_mail"]) == ("applied", None)
    assert old["status"] == "rejected" and old["last"] == "2026-02-01"


def test_silence_new_confirmations_and_past_deadlines(tmp_path):
    root = vault(tmp_path, "2026-11-01,Acme,Intern,internship,applied,,acme,\n"
                           "2026-11-01,Delta,Intern,internship,in_process,,delta,\n"
                           "2027-01-02,Beta,Intern,internship,applied,,beta,\n",
                 info={"mail_ignore": ["contest"], "upcoming": [
                     {"title_en": "Undated"}, {"title_en": "Past", "date": "2027-01-19"},
                     {"title_en": "Next", "date": "2027-01-20"}]})
    data = load(root,
                ("2027-01-12", "Omega <jobs@omega.test>", "Thanks for applying to Omega", ""),
                ("2027-01-12", "Contest <hi@contest.test>", "Your job application was received", ""),
                ("2027-01-12", "Omega <jobs@omega.test>", "Verify your account", "Thanks for applying"),
                ("2026-10-01", "Old <jobs@old.test>", "Thanks for applying to Old", ""))
    # Before the ledger's first row the owner has already sorted things out, so nothing older is added.
    assert {a["company"]: a["status"] for a in data["applications"]} == {
        "Acme": "no_reply", "Delta": "in_process", "Beta": "applied", "Omega": "applied"}
    omega = next(a for a in data["applications"] if a["company"] == "Omega")
    assert applications.UNDO_KEY.fullmatch(omega["auto"]) and omega["open"]
    assert [u["title_en"] for u in data["upcoming"]] == ["Next", "Undated"]
    assert data["mail"] is True and load(root)["mail"] is False


def test_automatic_changes_can_be_undone_and_are_listed(tmp_path):
    root = vault(tmp_path, "2027-01-02,Beta,Intern,internship,applied,,beta,\n",
                 info={"path": [{"lane": "work", "title_en": "Founder", "start": "2026"}]})
    filed(root, "n1", "2027-01-10", "Liman 2027 competition: deadline 15 Feb 2027")
    filed(root, "n2", "2027-01-11", "Won 1st place at the Liman Simulation Hackathon")
    mails = [("2027-01-12", "Omega <jobs@omega.test>", "Thanks for applying to Omega", ""),
             ("2027-01-13", "Beta <jobs@beta.test>", "Application update", "We regret to inform you")]
    data = load(root, *mails)
    beta = next(a for a in data["applications"] if a["company"] == "Beta")
    keys = [next(a for a in data["applications"] if a["company"] == "Omega")["auto"], beta["status_auto"],
            data["upcoming"][0]["auto"], data["path"][-1]["auto"]]
    assert beta["status"] == "rejected" and [k.split(":")[0] for k in keys] == ["app", "status", "due", "path"]
    assert "auto" not in data["path"][0] and data["undone"] == []
    back = load(root, *mails, undone=dict.fromkeys(keys, ""))
    assert [(a["company"], a["status"]) for a in back["applications"]] == [("Beta", "applied")]
    assert back["upcoming"] == [] and len(back["path"]) == 1
    assert sorted(u["key"] for u in back["undone"]) == sorted(keys)
    assert next(u for u in back["undone"] if u["key"] == keys[1]) == {
        "key": keys[1], "title": "Beta", "status": "rejected", "date": "2027-01-13"}


def test_full_text_decides_a_status_the_excerpt_leaves_open(tmp_path):
    root = vault(tmp_path, "2027-01-02,Beta,Intern,internship,applied,,beta,\n")
    update = ("2027-01-13", "Beta <jobs@beta.test>", "Application update", "Dear candidate, thank you for your time")
    key = applications.mail_key("2027-01-13T10:00:00Z", update[2], update[1])
    assert load(root, update)["applications"][0]["status"] == "applied"
    assert load(root, update, texts={key: "Thank you. You were not selected."})["applications"][0]["status"] == "rejected"


def test_an_accepted_programme_is_settled_and_a_job_offer_is_open(tmp_path):
    root = vault(tmp_path, "2027-01-02,Beta,Intern,internship,offer,,beta,\n2027-01-02,Liman,,accelerator,offer,,liman,\n")
    assert {a["company"]: (a["group"], a["open"]) for a in load(root)["applications"]} == {
        "Beta": ("job", True), "Liman": ("program", False)}


def test_undo_endpoint_stores_only_valid_keys(tmp_path, monkeypatch):
    from test_web import Decisions, Store, login, req, running_server

    from defter.timeline import db

    root = vault(tmp_path / "vault", "2027-01-02,Beta,Intern,internship,applied,,beta,\n")
    monkeypatch.setenv("BRAIN_REPO", str(root))
    monkeypatch.setenv("CFV_DATA", str(tmp_path / "data"))
    store = Store(db.init_db(tmp_path / "test.sqlite"), Decisions(tmp_path / "decisions.sqlite"),
                  require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(store, tmp_path) as port:
        response, _ = login(port)
        headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0], "Origin": f"http://127.0.0.1:{port}",
                   "Content-Type": "application/json"}
        response, body = req(port, "GET", "/api/career", headers=headers)
        assert response.status == 200 and [a["company"] for a in json.loads(body)["applications"]] == ["Beta"]

        def undo(key, value):
            return req(port, "POST", "/api/career/undo", json.dumps({"key": key, "undone": value}), headers)[0].status
        path = applications.undone_path(tmp_path / "data")
        assert undo("app:0123456789abcdef", True) == 200 and list(applications.read_undone(path)) == ["app:0123456789abcdef"]
        assert undo("app:0123456789abcdef", False) == 200 and applications.read_undone(path) == {}
        assert undo("app:../../x", True) == 400
        assert req(port, "POST", "/api/career/undo", "{}", {**headers, "Cookie": ""})[0].status == 401
    assert (root / career.FOLDER / "applications.csv").read_text(encoding="utf-8").count("\n") == 2  # the ledger is never written


def test_failed_courses_earn_no_credit(tmp_path):
    courses = ("2026-fall,A 1,One,Bir,6,AA\n2026-fall,A 2,Two,İki,4,FF\n2026-fall,A 3,Three,Üç,5,FF\n"
               "2026-transfer,T 1,Four,Dört,6,DD(NI)\n2027-spring,A 3,Three,Üç,5,\n")
    ed = career.read(vault(tmp_path, courses=courses, info={"education": {"ects_required": 240}}))["education"]
    assert (ed["passed"], ed["failed"], ed["in_progress"]) == (12, 9, 5)
    assert [c["code"] for c in ed["retakes"]] == ["A 2"]  # A 3 is already being retaken
    fall = ed["terms"][0]
    assert (fall["ects"], fall["earned"], fall["gpa"]) == (15, 6, 1.6)


def test_timeline_is_home_and_career_has_both_languages():
    html, app = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "app.js"))
    assert "hash.slice(1) : 'tl')" in app
    assert re.search(r'<section id="tl" class="view">', html)
    assert re.search(r'<section id="records"[^>]* hidden>', html)
    assert re.findall(r'data-tab="(\w+)"', html)[0] == "tl"
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    source = (STATIC / "career.js").read_text(encoding="utf-8") + html
    for key in set(re.findall(r"['\"](career\.[a-z_.]+[a-z_])['\"]", source)):
        assert i18n.count(f"'{key}':") == 2, key


def test_career_opens_on_applications_and_ends_with_education():
    html, app, js = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "career.js"))
    order = ["applications", "path", "education"]
    assert re.findall(r'data-career-subtab="(\w+)"', html) == order
    assert re.findall(r'data-career-panel="(\w+)"', html) == order
    assert re.findall(r'data-career-panel="(\w+)" role="tabpanel">', html) == ["applications"]  # the others start hidden
    assert "const CAREER_SUBTABS = ['applications', 'path', 'education'];" in app
    assert html.index('id="career-due"') < html.index('id="career-open"') < html.index('id="career-closed"')
    path = js[js.index("function renderPath"):js.index("function gpaChart")]
    assert "<svg" not in path
    assert " style=" not in js + html[html.index('<section id="career"'):html.index('<section id="fitness"')]


def test_every_status_and_group_has_a_name_in_both_languages():
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    keys = [f"st.{s}" for s in ("draft", "applied", "in_process", "offer", "accepted", "answered", "rejected", "no_reply", "withdrawn")]
    for key in keys + ["group.job", "group.program", "lane.work", "lane.education", "lane.award"]:
        assert i18n.count(f"'career.{key}':") == 2, key


def test_timeline_does_not_paint_before_its_colours_are_loaded():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert re.search(r"\.on\('tick', draw\)\s*\.stop\(\);", app)


def test_real_vault_career_smoke():
    real = Path.home() / "brain/repo"
    if not (real / career.FOLDER / "career.json").exists():
        pytest.skip("private vault not present")
    ed = career.read(real)["education"]
    for term in ed["terms"]:  # typed-in courses must reproduce the official term average
        graded = [(c["ects"], career.POINTS[c["grade"]]) for c in term["courses"] if c["grade"] in career.POINTS]
        if graded and term["cumulative"] is not None:
            assert round(sum(e * p for e, p in graded) / sum(e for e, _ in graded), 2) == term["gpa"], term["id"]
