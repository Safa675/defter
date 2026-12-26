"""Contradictions in the notes: candidates, trust order, one commit per correction, undo. Every note here is made up."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from defter.tools.brain import brain_facts

brain_checks = brain_facts.checks
COMPILE = Path(brain_facts.__file__).resolve().parents[1] / "compile" / "compile_core.py"
LEASE = "- **Rent.** The pottery studio rent is `8,500 TL` per month."
BUDGET = "Fixed costs: pottery studio rent 8,500 TL per month, clay is extra."


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def record(root: Path, eid: str, date: str, title: str, result: str, *, kind="fact", topic="studio", context="Test note.",
           evidence="none") -> str:
    rel = f"distillations/{date[:4]}/{date}-{topic}-{eid}.md"
    write(root, rel, f"---\ntype: note\ntitle: {json.dumps(title)}\nkind: {kind}\ntopic: {topic}\ndate: {date}\nid: {eid}\n"
                     f"---\n\n# {title}\n\n- **Context:** {context}\n- **Decision/Result:** {result}\n"
                     f"- **Evidence:** {evidence}\n- **Next action:** none\n")
    return rel


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    root = tmp_path / "vault"
    write(root, "notes/studio.md", f"# Studio\n\n**Date:** written 2031-02-01\n\n{LEASE}\n- The kiln is blue.\n")
    write(root, "notes/budget.md", f"# Budget\n\n**Date:** written 2031-02-03\n\n{BUDGET}\n")
    write(root, "core/src/10-who.md", "## Who\n\n- Runs a pottery studio with 14 glaze recipes on the shelf.\n")
    record(root, "aaaaaaaaa1", "2031-03-10", "Pottery studio rent is 9,200 TL per month",
           "The signed contract sets the pottery studio rent at 9,200 TL per month.", evidence="signed contract, page 1")
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
    monkeypatch.setattr(brain_checks, "today", lambda: "2031-04-01")
    return root


def keep(text):
    return text, 0


def answering(make):
    """A stand-in for the AI. `make` gets each group's labelled statements; the prompts are kept for inspection."""
    prompts = []

    def ai(prompt, model):
        prompts.append(prompt)
        groups = []
        for block in prompt.split("### Group ")[1:]:
            lines = block.splitlines()
            said = {ln.split(" ", 1)[0]: ln for ln in lines[1:] if ln and ln[0] in "PR"}
            groups.append({"id": int(lines[0]), "verdict": "fine", **(make(said) or {})})
        return {"groups": groups}

    ai.prompts = prompts
    return ai


def fix_rent(said):
    if not any("8,500 TL" in s for s in said.values()):
        return None
    return {"verdict": "wrong", "fact": "studio rent", "fact_tr": "atölye kirası", "right": "R1", "right_source": "official",
            "edits": [{"in": k, "source": "owner", "old": "8,500 TL", "new": "9,200 TL"} for k in said if k[0] == "P"],
            "why": "The signed contract says 9,200 TL.", "why_tr": "İmzalı sözleşme 9.200 TL diyor."}


def run(root, ai, **kw):
    return brain_facts.run(root, keep, ai, model="fake", compile_path=COMPILE, **kw)


def entries(root, state=None):
    return [e for e in brain_checks.load(root, "facts")["entries"] if state in (None, e["state"])]


def test_two_mentions_of_one_fact_give_one_entry_and_one_commit(vault):
    ai = answering(fix_rent)
    n = run(vault, ai)
    assert (n["corrected"], n["unclear"], len(ai.prompts)) == (1, 0, 1)
    [entry] = entries(vault)
    assert [e["path"] for e in entry["edits"]] == ["notes/budget.md", "notes/studio.md"] or \
           [e["path"] for e in entry["edits"]] == ["notes/studio.md", "notes/budget.md"]
    assert entry["winner"]["path"].startswith("distillations/2031/") and entry["source"] == "official"
    assert LEASE.replace("8,500", "9,200") in (vault / "notes/studio.md").read_text()
    assert BUDGET.replace("8,500", "9,200") in (vault / "notes/budget.md").read_text()
    # One commit holds the correction and nothing else; the ledger follows in its own.
    ledger, correction = git(vault, "log", "--format=%h", "-2").split()
    assert git(vault, "show", "--name-only", "--format=", correction).split() == ["notes/budget.md", "notes/studio.md"]
    message = git(vault, "log", "-1", "--format=%B", correction)
    assert "8,500 TL -> 9,200 TL" in message and "signed contract" in message
    assert git(vault, "show", "--name-only", "--format=", ledger).split() == ["checks/facts.json"]


def test_next_run_asks_nothing_new(vault):
    run(vault, answering(fix_rent))
    ai = answering(fix_rent)
    assert run(vault, ai)["new"] == 0 and ai.prompts == []


def test_undo_restores_the_text_and_the_change_is_not_made_again(vault):
    before = (vault / "notes/studio.md").read_text()
    run(vault, answering(fix_rent))
    brain_facts.undo(vault, entries(vault)[0]["id"], COMPILE)
    assert (vault / "notes/studio.md").read_text() == before
    assert git(vault, "status", "--porcelain") == ""
    assert [e["state"] for e in entries(vault)] == ["undone"]
    # Not even when a new record brings the same pair back in front of the AI.
    record(vault, "aaaaaaaaa2", "2031-03-20", "Pottery studio rent is 9,200 TL per month", "The contract for the pottery "
           "studio says a rent of 9,200 TL per month.", evidence="signed contract")
    n = run(vault, answering(fix_rent))
    assert n["new"] == 1 and n["corrected"] == 0
    assert (vault / "notes/studio.md").read_text() == before
    with pytest.raises(brain_checks.Refused):
        brain_facts.undo(vault, entries(vault)[0]["id"], COMPILE)


def test_a_correction_reverted_by_hand_counts_as_undone(vault):
    run(vault, answering(fix_rent))
    git(vault, "revert", "--no-edit", "HEAD~1")
    run(vault, answering(fix_rent))
    assert [e["state"] for e in entries(vault)] == ["undone"]
    assert "8,500" in (vault / "notes/studio.md").read_text()


def test_undo_works_after_the_line_changed_elsewhere_and_refuses_when_the_value_is_gone(vault):
    run(vault, answering(fix_rent))
    entry = entries(vault)[0]
    page = vault / "notes/studio.md"
    page.write_text(page.read_text().replace("per month.", "per month, paid on the 5th."))
    git(vault, "commit", "-qam", "edit")
    budget = vault / "notes/budget.md"
    budget.write_text(budget.read_text().replace("9,200 TL", "a lot"))
    git(vault, "commit", "-qam", "edit 2")
    with pytest.raises(brain_checks.Refused) as ex:
        brain_facts.undo(vault, entry["id"], COMPILE)
    assert ex.value.code == "changed" and "9,200" in page.read_text()   # all or nothing
    budget.write_text(budget.read_text().replace("a lot", "9,200 TL"))
    git(vault, "commit", "-qam", "edit 3")
    brain_facts.undo(vault, entry["id"], COMPILE)
    assert "`8,500 TL` per month, paid on the 5th." in page.read_text()


def test_profile_is_corrected_in_its_source_and_the_digest_is_compiled(vault):
    subprocess.run(["python3", "-I", str(COMPILE), "--root", str(vault)], check=True, capture_output=True)
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", "digest")
    record(vault, "aaaaaaaaa3", "2031-03-12", "Glaze recipes counted: 19, the 14 is outdated",
           "The owner stated that the pottery studio has 19 glaze recipes; the 14 glaze recipes on the shelf is outdated.")

    def fix(said):
        if any("14 glaze" in s for k, s in said.items() if k[0] == "P"):
            return {"verdict": "wrong", "fact": "glaze recipes", "right": "R1", "right_source": "owner", "why": "newer",
                    "edits": [{"in": "P1", "source": "owner", "old": "14 glaze", "new": "19 glaze"}]}

    assert run(vault, answering(fix))["corrected"] == 1
    assert "19 glaze" in (vault / "core/src/10-who.md").read_text()
    assert "19 glaze" in (vault / "core/digest.md").read_text()
    assert git(vault, "show", "--name-only", "--format=", "HEAD~1").split() == ["core/digest.md", "core/src/10-who.md"]
    assert "core/digest.md" not in {e["path"] for x in entries(vault) for e in x["edits"]}
    with pytest.raises(brain_checks.Refused):
        brain_facts.swap(vault, [{"path": "core/digest.md", "old_line": "a", "new_line": "b"}], "old_line", "new_line")


def test_dated_measurements_never_reach_the_ai(vault):
    write(vault, "notes/kiln.md", "# Kiln\n\n- 2031-01-05: kiln load weighed 40 kg before firing.\n"
                                  "- 2031-02-05: kiln load weighed 46 kg before firing.\n")
    record(vault, "aaaaaaaaa4", "2031-03-05", "Kiln load weighed 52 kg before firing", "The kiln load weighed 52 kg before "
           "firing.")
    found = brain_facts.candidates(vault, brain_checks.filed(vault))
    assert not [g for g in found if any(c["path"] == "notes/kiln.md" for c in g["pages"])]


def test_changed_opinion_is_left_alone(vault):
    before = git(vault, "rev-parse", "HEAD:notes")
    n = run(vault, answering(lambda said: None))   # the AI calls every pair fine
    assert n["fine"] == n["new"] and not entries(vault) and git(vault, "rev-parse", "HEAD:notes") == before


def rent_group(root):
    return next(g for g in brain_facts.candidates(root, brain_checks.filed(root)) if g["pages"][0]["unit"] == "tl")


def verdict(root, **change):
    group = rent_group(root)
    said = {k: brain_facts.statement(c) for k, c in brain_facts.labelled(group).items()}
    return brain_facts.judge(group, {**fix_rent(said), **change}, root, keep)["verdict"]


def test_order_of_trust(vault):
    assert verdict(vault) == "wrong"
    edits = fix_rent({"P1": "8,500 TL"})["edits"]
    # An agent's inference never beats the owner's statement, nor the owner an official document.
    assert verdict(vault, right_source="agent") == "unclear"
    assert verdict(vault, right_source="owner", edits=[{**edits[0], "source": "official"}]) == "unclear"
    # Between equals the newer one wins, and the page may not win against itself.
    assert verdict(vault, edits=[{**edits[0], "source": "official"}]) == "wrong"
    assert verdict(vault, right="P1") == "unclear"


def test_official_needs_a_document_in_the_text(vault):
    assert brain_facts.trusted_as("official", "The assistant counted 12 bowls") == "agent"
    assert brain_facts.trusted_as("official", "In the survey 12 potters said yes") == "agent"
    assert brain_facts.trusted_as("owner", "The owner stated 12 bowls") == "owner"
    assert brain_facts.trusted_as("official", "Signed contract: 12 bowls") == "official"


@pytest.mark.parametrize("edit", [
    {"old": "8,501 TL", "new": "9,200 TL"},            # not in the line
    {"old": "8,500 TL", "new": "9,300 TL"},            # a number nobody wrote
    {"old": "8,500 TL", "new": "9,200 TL\n- extra"},   # more than one line
    {"old": "8,500 TL", "new": "8,500 TL"},
    {"in": "R1", "old": "9,200 TL", "new": "8,500 TL"},   # records are never changed
])
def test_an_edit_that_does_not_fit_changes_nothing(vault, edit):
    assert verdict(vault, edits=[{"in": "P1", "source": "agent", **edit}]) == "unclear"


def test_unclear_pair_is_listed_once_and_changes_nothing(vault):
    def unsure(said):
        return {"verdict": "unclear", "fact": "studio rent", "why": "No source."} if "TL" in str(said) else None

    head = git(vault, "rev-parse", "HEAD:notes")
    assert run(vault, answering(unsure))["unclear"] == 1
    [entry] = entries(vault, "unclear")
    assert len(entry["statements"]) >= 2 and git(vault, "rev-parse", "HEAD:notes") == head
    record(vault, "aaaaaaaaa5", "2031-03-21", "Pottery studio rent is 9,400 TL per month", "Pottery studio rent 9,400 TL per "
           "month.")
    run(vault, answering(unsure))
    assert len(entries(vault, "unclear")) == 1
    # Somebody settles it by hand: the pair leaves the list.
    page = vault / entry["edits"][0]["path"]
    page.write_text(page.read_text().replace("8,500", "9,400"))
    git(vault, "commit", "-qam", "settled")
    run(vault, answering(lambda said: None))
    assert not entries(vault, "unclear")


def test_a_line_that_was_corrected_is_not_unclear_as_well(vault):
    write(vault, "notes/kiln.md", "# Kiln\n\n**Date:** written 2031-02-01\n\n- The stoneware kiln holds 40 bowls; the "
                                  "stoneware kiln needs 6 shelves.\n")
    record(vault, "aaaaaaaaa5", "2031-03-11", "Stoneware kiln holds 48 bowls", "The stoneware kiln holds 48 bowls.", topic="kiln")
    record(vault, "aaaaaaaaa6", "2031-03-12", "Stoneware kiln needs 7 shelves", "The stoneware kiln needs 7 shelves.", topic="kiln")
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", "kiln")

    def judge(said):
        if any("48 bowls" in s for s in said.values()):
            return {"verdict": "wrong", "fact": "bowls", "right": "R1", "right_source": "agent", "why": "counted again",
                    "edits": [{"in": "P1", "source": "agent", "old": "40 bowls", "new": "48 bowls"}]}
        return {"verdict": "unclear", "fact": "shelves"} if any("7 shelves" in s for s in said.values()) else None

    run(vault, answering(judge))
    assert "48 bowls" in (vault / "notes/kiln.md").read_text()
    assert [e["fact"] for e in entries(vault)] == ["bowls"]


def test_a_page_with_uncommitted_work_waits_for_the_next_run(vault):
    page = vault / "notes/studio.md"
    page.write_text(page.read_text() + "half a sentence")
    n = run(vault, answering(fix_rent))
    assert n["corrected"] == 0 and not entries(vault) and "8,500" in page.read_text()
    git(vault, "commit", "-qam", "done")
    assert run(vault, answering(fix_rent))["corrected"] == 1


def test_other_staged_work_stays_out_of_the_commits(vault):
    write(vault, "notes/other.md", "# Other\n")
    git(vault, "add", "notes/other.md")
    run(vault, answering(fix_rent))
    assert git(vault, "status", "--porcelain") == "A  notes/other.md"


def test_failed_or_missing_answers_are_asked_again(vault):
    def broken(prompt, model):
        raise RuntimeError("quota")

    n = run(vault, broken)
    assert n["failed"] == 1 and n["left"] == n["new"] > 0
    n = run(vault, lambda prompt, model: {"groups": []})
    assert n["left"] == n["new"] > 0
    assert run(vault, answering(fix_rent))["corrected"] == 1


def test_undo_is_refused_on_a_mirror_of_the_vault(vault):
    run(vault, answering(fix_rent))
    path = vault / "checks/facts.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "host": "another-machine"}))
    with pytest.raises(brain_checks.Refused) as ex:
        brain_facts.undo(vault, entries(vault)[0]["id"], COMPILE)
    assert ex.value.code == "mirror"


def test_reading_values():
    def found(text):
        return [(u, v) for _, u, v, *_ in brain_facts.values(text)]

    assert found("The studio holds 1.250 bowls and 40% are glazed") == [("bowl", 1250.0), ("%", 40.0)]
    assert ("tl", 1350000.0) in found("a grant of TL 1.35M")
    assert found("GPA 2.75") == [("gpa", 2.75)] and found("60 of 120 credits passed")[0] == ("credit", 60.0)
    assert found("Fall 25–26 and POT 202 on 2031-02-03, March 2031") == []
    assert found("The lease ends 2031-06-30") == [("date", "2031-06-30")]
    assert brain_facts.days_in("on Apr 12, 2031 and 3 Mayıs 2031; 05.06.2031") == ["2031-04-12", "2031-05-03", "2031-06-05"]
    a, b = ({"kind": "number", "value": v} for v in (1.35e6, 1.35e6 + 400))
    assert brain_facts.same_value(a, b) and not brain_facts.same_value(a, {**b, "value": 1.5e6})


def test_command_line(vault, capsys):
    from defter.tools.brain import brain

    assert brain.main(["facts", "--repo", str(vault)]) == 0
    assert "1 group(s) to judge" in capsys.readouterr().out
    assert git(vault, "status", "--porcelain") == ""
