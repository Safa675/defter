"""Big decisions: picking, check dates, verdicts that name a later source, corrections. Every decision here is made up."""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess

import pytest

from defter.tools.brain import brain_decisions
from tests.test_brain_facts import git, keep, record

checks = brain_decisions.checks


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    root = tmp_path / "vault"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    decide(root, "b000000001", "2031-01-10", "Sell pottery only to restaurants", "The studio drops retail and sells pottery "
           "only to restaurants.", context="Retail customers took too much time.")
    decide(root, "b000000002", "2031-01-12", "Move the kiln to the garden shed", "The kiln moves to the garden shed.")
    for i in range(8):
        decide(root, f"b00000001{i}", "2031-01-14", f"Rename button label {i} in the shop CSS file",
               f"The button label {i} changes in shop.css, PR #{i}.")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
    today(monkeypatch, "2031-02-02")
    return root


def today(monkeypatch, day):
    monkeypatch.setattr(checks, "today", lambda: day)


def decide(root, eid, date, title, result, **kw):
    return record(root, eid, date, title, result, **{"kind": "decision", **kw})


def ai(picks=(), answer=lambda title, sources: None):
    """A stand-in: picks the named titles, and answers each check from its title and its sources."""
    def ask(prompt, model):
        ask.prompts.append(prompt)
        if '"picks"' in prompt:
            found = re.findall(r"^(D\d+) (\S+) \[\w+\] (.+?) \| ", prompt, re.M)
            return {"picks": [{"id": d, "title": t, "title_tr": f"TR {t}", "reason": "why", "reason_tr": "neden", "sign":
                               "it sells", "sign_tr": "satıyor", "check": "2031-03-01"} for d, _, t in found if t in picks]}
        out = []
        for block in prompt.split("\n### ")[1:]:
            n, title = re.match(r"(\d+)\. (?:NOT )?DUE: (.+?) \(decided", block).groups()
            sources = dict(re.findall(r"^(E\d+) \S+ \[\w*\] (.+)$", block, re.M))
            out.append({"id": int(n), "verdict": "none", **(answer(title, sources) or {})})
        return {"checks": out}

    ask.prompts = []
    return ask


RESTAURANTS, KILN = "Sell pottery only to restaurants", "Move the kiln to the garden shed"


def run(root, fake, **kw):
    return brain_decisions.run(root, keep, fake, model="fake", **kw)


def listed(root):
    return {e["title"]: e for e in checks.load(root, "decisions")["entries"]}


def label(sources, part):
    return next((k for k, text in sources.items() if part in text), None)


def test_picks_once_from_a_finished_month_and_keeps_trivia_low(vault, monkeypatch):
    decide(vault, "b000000003", "2031-02-01", "Quit the pottery fair", "No fair this year.")   # the month is not over
    fake = ai([RESTAURANTS, KILN, "Quit the pottery fair"])
    assert run(vault, fake)["picked"] == 2
    assert set(listed(vault)) == {RESTAURANTS, KILN}
    assert "at most 2" in fake.prompts[0] and "Quit the pottery fair" not in fake.prompts[0]
    entry = listed(vault)[RESTAURANTS]
    assert (entry["verdict"], entry["check"], entry["date"]) == ("none", "2031-03-01", "2031-01-10")
    assert entry["title_tr"].startswith("TR") and entry["record"].endswith("b000000001.md")
    assert git(vault, "show", "--name-only", "--format=", "HEAD").split() == ["checks/decisions.json"]
    again = ai([RESTAURANTS])
    assert run(vault, again)["picked"] == 0 and again.prompts == []
    shortlist = brain_decisions.open_months(checks.filed(vault), {"entries": []})["2031-01"]
    assert {e["title"] for e in shortlist[:2]} == {RESTAURANTS, KILN}


def test_a_month_never_gives_more_than_its_share(vault):
    for i in range(30):
        decide(vault, f"b0000001{i:02}", "2031-01-20", f"Stop glaze supplier {i}", "Another supplier.")
    run(vault, ai([f"Stop glaze supplier {i}" for i in range(30)]))
    assert len(listed(vault)) == 5


def test_no_verdict_without_a_later_source(vault, monkeypatch):
    run(vault, ai([RESTAURANTS]))
    today(monkeypatch, "2031-03-02")
    record(vault, "c000000001", "2031-02-20", "Three restaurants order pottery every month", "The studio sells pottery to "
           "three restaurants.")
    n = run(vault, ai(answer=lambda t, s: {"verdict": "held", "evidence": ["E9"], "why": "trust me"}))
    assert n["held"] == 0 and listed(vault)[RESTAURANTS]["verdict"] == "none"
    today(monkeypatch, "2031-04-02")
    n = run(vault, ai(answer=lambda t, s: {"verdict": "reversed", "evidence": [], "why": "no link"}))
    assert n["reversed"] == 0 and listed(vault)[RESTAURANTS]["verdict"] == "none"
    today(monkeypatch, "2031-05-02")
    n = run(vault, ai(answer=lambda t, s: {"verdict": "held", "evidence": [label(s, "Three restaurants")], "why": "Orders."}))
    entry = listed(vault)[RESTAURANTS]
    assert n["held"] == 1 and entry["verdict"] == "held"
    assert [e["ref"] for e in entry["evidence"]] == ["distillations/2031/2031-02-20-studio-c000000001.md"]
    assert all(e["day"] > entry["date"] for e in entry["evidence"])


def test_held_waits_for_the_check_date(vault):
    record(vault, "c000000001", "2031-02-01", "Restaurants instead of retail works", "The studio sells pottery to restaurants.",
           kind="decision")
    run(vault, ai([RESTAURANTS], lambda t, s: {"verdict": "held", "evidence": ["E1"], "why": "early"}))
    assert listed(vault)[RESTAURANTS]["verdict"] == "none"


def test_held_needs_a_source_from_the_second_half_of_the_wait(vault, monkeypatch):
    run(vault, ai([RESTAURANTS]))   # decided 2031-01-10, checked 2031-03-01, halfway 2031-02-04
    record(vault, "c000000001", "2031-02-03", "Three restaurants order pottery", "The studio sells pottery to restaurants.")
    today(monkeypatch, "2031-03-02")
    held = ai(answer=lambda t, s: {"verdict": "held", "evidence": ["E1"], "why": "Orders."})
    assert run(vault, held)["held"] == 0 and "held needs a source from 2031-02-04 on" in held.prompts[-1]
    record(vault, "c000000002", "2031-03-10", "Five restaurants order pottery", "The studio sells pottery to restaurants.")
    today(monkeypatch, "2031-04-02")
    assert run(vault, ai(answer=lambda t, s: {"verdict": "held", "evidence": [label(s, "Five")], "why": "Orders."}))["held"] == 1


def test_a_later_decision_closes_the_earlier_one_on_that_day(vault):
    new = decide(vault, "c000000002", "2031-01-30", "Sell pottery to retail customers again, not only to restaurants",
                 "The studio reopens retail and no longer sells pottery only to restaurants.")

    def answer(title, sources):
        return {"verdict": "reversed", "replaced_by": label(sources, "retail customers again"), "why": "Retail is back.",
                "why_tr": "Perakende geri geldi."} if title == RESTAURANTS else None

    assert run(vault, ai([RESTAURANTS, KILN], answer))["reversed"] == 1
    entry = listed(vault)[RESTAURANTS]
    assert (entry["verdict"], entry["replaced_by"], entry["closed"]) == ("reversed", new, "2031-01-30")
    assert entry["evidence"][0]["ref"] == new and listed(vault)[KILN]["verdict"] == "none"
    quiet = ai(answer=answer)
    run(vault, quiet)
    assert quiet.prompts == []   # closed, and nothing new about the other one


def test_a_corrected_verdict_survives_the_next_run_and_a_rebuild(vault, monkeypatch):
    run(vault, ai([RESTAURANTS, KILN]))
    brain_decisions.correct(vault, listed(vault)[RESTAURANTS]["id"], verdict="held")
    assert git(vault, "status", "--porcelain") == ""
    today(monkeypatch, "2031-06-01")
    decide(vault, "c000000003", "2031-05-01", "Sell pottery to retail customers again", "Not only to restaurants.")
    fake = ai([RESTAURANTS], lambda t, s: {"verdict": "reversed", "replaced_by": "E1", "why": "x"})
    run(vault, fake)
    assert listed(vault)[RESTAURANTS]["verdict"] == "held" and listed(vault)[RESTAURANTS]["owner"]
    assert not any(f"DUE: {RESTAURANTS}" in p for p in fake.prompts)
    # The list lives in the vault, so a fresh checkout and a rebuilt database still have it.
    copy = vault.parent / "copy"
    subprocess.run(["git", "clone", "-q", str(vault), str(copy)], check=True)
    assert listed(copy)[RESTAURANTS]["verdict"] == "held"
    brain_decisions.correct(vault, listed(vault)[RESTAURANTS]["id"], verdict="auto")
    assert listed(vault)[RESTAURANTS]["verdict"] == "none" and "owner" not in listed(vault)[RESTAURANTS]


def test_a_removed_decision_is_not_picked_or_asked_again(vault, monkeypatch):
    run(vault, ai([KILN]))
    brain_decisions.correct(vault, listed(vault)[KILN]["id"], removed=True)
    today(monkeypatch, "2031-06-01")
    data = checks.load(vault, "decisions")
    data["months"] = {}
    checks.save(vault, "decisions", data)
    fake = ai([KILN, RESTAURANTS])
    run(vault, fake)
    assert listed(vault)[KILN]["removed"] is True and len(listed(vault)) == 2
    assert not any(f"DUE: {KILN}" in p for p in fake.prompts)


def test_failed_calls_lose_nothing(vault, monkeypatch):
    def broken(prompt, model):
        raise RuntimeError("quota")

    assert run(vault, broken)["failed"] == 1 and listed(vault) == {}
    assert run(vault, ai([RESTAURANTS]))["picked"] == 1
    record(vault, "c000000001", "2031-02-20", "Three restaurants order pottery", "Pottery goes to three restaurants.")
    today(monkeypatch, "2031-03-02")
    assert run(vault, broken)["left"] == 1
    n = run(vault, ai(answer=lambda t, s: {"verdict": "held", "evidence": ["E1"], "why": "Orders."}))
    assert n["held"] == 1


def test_commits_and_mail_count_as_evidence(vault, monkeypatch, tmp_path):
    db = tmp_path / "t.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE event (kind, external_id, local_date, title, body, payload)")
        conn.executemany("INSERT INTO event VALUES (?, ?, ?, ?, ?, ?)", [
            ("commit", "x1", "2031-02-21", "shop: list pottery for restaurants only", "",
             json.dumps({"sha": "abc123", "repo": "someone/shop"})),
            ("email", "m1", "2031-02-22", "Order: pottery for our restaurants", "Kimden: a\nTwelve pottery plates.", "{}"),
            ("whatsapp", "w1", "2031-02-22", "pottery restaurants", "never read", "{}")])
    run(vault, ai([RESTAURANTS]))
    today(monkeypatch, "2031-03-02")
    seen = {}

    def answer(title, sources):
        seen.update(sources)
        return {"verdict": "held", "evidence": [label(sources, "shop:"), label(sources, "Order:")], "why": "Orders."}

    run(vault, ai(answer=answer), db=db)
    assert {(e["type"], e["ref"]) for e in listed(vault)[RESTAURANTS]["evidence"]} == {("commit", "abc123"), ("mail", "m1")}
    assert "never read" not in str(seen)


def test_check_day_stays_reasonable():
    assert brain_decisions.check_day("2031-01-10", "2031-04-01") == "2031-04-01"
    assert brain_decisions.check_day("2031-01-10", "2031-01-11") == "2031-01-24"
    assert brain_decisions.check_day("2031-01-10", "2040-01-01") == "2032-01-10"
    assert brain_decisions.check_day("2031-01-10", "soon") == "2031-04-10"


def test_command_line(vault, capsys):
    from defter.tools.brain import brain

    assert brain.main(["decisions", "--repo", str(vault)]) == 0
    assert "1 month(s) to pick from" in capsys.readouterr().out
    assert not (vault / "checks").exists()
