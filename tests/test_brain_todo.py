"""Dated todos: from the model's answer, through the inbox, onto the owner's list."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from defter.tools.brain import brain, brain_todo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "defter" / "tools" / "distill"))
import brain_distill as distill  # noqa: E402

DAY = (dt.date.today() + dt.timedelta(days=30)).isoformat()
LATER = (dt.date.today() + dt.timedelta(days=40)).isoformat()
LIST = (f"---\npinned: true\n---\n\n# Work\n\n## Dated\n- [ ] `{DAY}` 10:00: Call the bank\n\n## Open\n- [ ] Buy a domain\n\n"
        f"# Personal\n\n## Dated\n- [ ] `{DAY}` 09:00–10:00: Final: MATH 101, B 204\n  bring a calculator\n"
        f"- [x] `{LATER}`: Pay rent\n\n## Open\n- [ ] Learn chess\n")


def item(due, task, topic="school", eid="x"):
    return {"id": eid, "due": due, "task": task, "topic": topic}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def vault(tmp_path):
    """A notes checkout with a remote, as the filing job has it."""
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "hub.git")], check=True)
    root = tmp_path / "vault"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "hub.git"), str(root)], check=True, capture_output=True)
    for k, v in (("user.name", "Test"), ("user.email", "test@example.invalid")):
        git(root, "config", k, v)
    git(root, "checkout", "-q", "-B", "main")
    path = root / brain_todo.TODO
    path.parent.mkdir(parents=True)
    path.write_text(LIST, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    git(root, "push", "-q", "origin", "main")
    return root


def add(root, title, *extra):
    return brain.main(["--repo", str(root), "add", "--kind", "todo", "--topic", "school", "--title", title,
                       "--context", "From a conversation.", "--result", "There is a date.", *extra])


def file_inbox(root):
    return brain.main(["--repo", str(root), "consolidate", "--push"])


def text(root):
    return (root / brain_todo.TODO).read_text(encoding="utf-8")


def test_lines_go_in_date_order_into_the_list_of_their_topic():
    new, added = brain_todo.add(LIST, [item(f"{DAY} 18:15", "Final: MATH 303, M 1"), item(DAY, "Send the offer", "work"),
                                       item(f"{LATER} 08:00", "Dentist")], DAY)
    lines = new.splitlines()
    assert len(added) == 3
    i = lines.index(f"- [ ] `{DAY}` 18:15: Final: MATH 303, M 1")
    assert (lines[i - 1], lines[i + 1]) == ("  bring a calculator", f"- [x] `{LATER}`: Pay rent")
    assert lines.index(f"- [ ] `{DAY}`: Send the offer") == lines.index(f"- [ ] `{DAY}` 10:00: Call the bank") - 1
    assert lines[lines.index(f"- [ ] `{LATER}` 08:00: Dentist") + 1] == ""
    assert [x for x in lines if x not in added] == LIST.splitlines()  # nothing else moved


@pytest.mark.parametrize("due,task", [(f"{DAY} 09:00", "MATH 101 finali"), (DAY, "Final: MATH 101"), (LATER, "Pay the rent"),
                                      ("2020-01-01", "Long gone")])
def test_listed_and_past_items_are_left_out(due, task):
    assert brain_todo.add(LIST, [item(due, task)], dt.date.today().isoformat()) == (LIST, [])


@pytest.mark.parametrize("due,task", [(f"{DAY} 09:00", "Dentist"), (DAY, "Final: MATH 202"), (f"{DAY} 14:00", "Final: MATH 101")])
def test_when_unsure_the_item_is_added(due, task):
    assert len(brain_todo.add(LIST, [item(due, task)], DAY)[1]) == 1


def test_lists_without_the_expected_headings():
    assert brain_todo.add("# Todo\n- [ ] Buy oats\n", [item(DAY, "Dentist")], DAY)[0] == (
        f"# Todo\n- [ ] Buy oats\n\n## Dated\n- [ ] `{DAY}`: Dentist\n")
    assert f"# Personal\n\n## Dated\n- [ ] `{DAY}`: Dentist\n" in brain_todo.add("", [item(DAY, "Dentist")], DAY)[0]


def test_filing_puts_it_on_the_list_and_pushes(vault, tmp_path):
    assert add(vault, "Dentist appointment", "--due", f"{DAY} 15:30", "--task", "Dişçi, Merkez Klinik") == 0
    assert file_inbox(vault) == 0
    line = f"- [ ] `{DAY}` 15:30: Dişçi, Merkez Klinik"
    assert line in text(vault)
    assert line in git(tmp_path / "hub.git", "show", f"main:{brain_todo.TODO}")
    assert git(vault, "status", "--porcelain") == ""


def test_a_deleted_item_does_not_come_back(vault):
    add(vault, "Dentist appointment", "--due", f"{DAY} 15:30", "--task", "Dişçi")
    file_inbox(vault)
    (vault / brain_todo.TODO).write_text(LIST, encoding="utf-8")
    git(vault, "commit", "-qam", "the owner deletes it")
    add(vault, "Dentist again", "--due", f"{DAY} 15:30", "--task", "Dişçi randevusu")
    assert file_inbox(vault) == 0
    assert text(vault) == LIST


def test_an_edit_made_elsewhere_at_the_same_moment_survives(vault, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "hub.git"), str(other)], check=True)
    real, raced = brain_todo.write, []

    def race(root, items, today=None):
        if not raced:
            raced.append(1)
            p = other / brain_todo.TODO
            p.write_text(p.read_text(encoding="utf-8").replace("Learn chess", "Learn chess well").replace(
                f"- [x] `{LATER}`: Pay rent", f"- [ ] `{DAY}` 15:00: Haircut\n- [x] `{LATER}`: Pay rent"), encoding="utf-8")
            git(other, "pull", "-q", "--rebase", "--autostash")
            git(other, "-c", "user.name=O", "-c", "user.email=o@example.invalid", "commit", "-qam", "phone edit")
            git(other, "push", "-q", "origin", "HEAD:main")
        return real(root, items, today)

    add(vault, "Dentist appointment", "--due", f"{DAY} 15:30", "--task", "Dişçi")
    with mock.patch("brain_todo.write", race):
        assert file_inbox(vault) == 0
    hub = git(tmp_path / "hub.git", "show", f"main:{brain_todo.TODO}")
    assert f"15:00: Haircut\n- [ ] `{DAY}` 15:30: Dişçi\n" in hub and "Learn chess well" in hub


def test_an_unfinished_edit_is_waited_for(vault):
    (vault / brain_todo.TODO).write_text(LIST + "- [ ] half typed\n", encoding="utf-8")
    add(vault, "Dentist appointment", "--due", f"{DAY} 15:30", "--task", "Dişçi")
    assert file_inbox(vault) == 1
    assert "Dişçi" not in text(vault)
    git(vault, "commit", "-qam", "typed")
    assert file_inbox(vault) == 0  # nothing new in the inbox, the item waited
    assert "Dişçi" in text(vault) and "half typed" in text(vault)


def test_entries_without_a_date_and_bad_dates(vault):
    assert add(vault, "No date") == 0
    assert add(vault, "Bad date", "--due", "next Friday") == 2
    assert add(vault, "Bad day", "--due", "2030-02-30") == 2
    assert file_inbox(vault) == 0
    assert text(vault) == LIST


def test_the_index_reads_entries_with_a_due_date(vault, tmp_path):
    from defter import store
    add(vault, "Dentist appointment", "--due", f"{DAY} 15:30", "--task", "Dişçi: \"Merkez\"")
    file_inbox(vault)
    store.refresh(tmp_path / "cfv.sqlite", vault)


def test_the_model_answer_reaches_the_inbox(vault, tmp_path, monkeypatch):
    rel = "conversations/claude-code/2026/10/20261024-1242-e392311d.md"
    conv = tmp_path / "archive" / rel
    conv.parent.mkdir(parents=True)
    conv.write_text('---\ntitle: "t"\nstarted: "2026-10-24T12:42:24+00:00"\n---\n\n' + "**user** · 12:00Z\nexam dates\n" * 40)
    answer = {"entries": [], "dates": [
        {"due": f"{DAY} 18:15", "topic": "school", "title": "MATH 303 final", "task": "Final: MATH 303", "evidence": "said"},
        {"due": f"{DAY} 09:00", "topic": "school", "title": "MATH 101 final", "task": "MATH 101 finali", "evidence": "said"},
        {"due": "2020-01-01", "topic": "school", "title": "Old", "task": "Old one"},
        {"due": "soon", "topic": "school", "title": "Vague", "task": "Vague"},
        {"due": DAY, "topic": "patients", "title": "Blocked", "task": "Blocked"}, "junk"]}
    prompts = []
    monkeypatch.setattr(distill, "ARCHIVE", tmp_path / "archive")
    monkeypatch.setattr(distill, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(distill, "REPO", vault)
    monkeypatch.setattr(distill, "backend_ready", lambda: (True, ""))
    monkeypatch.setattr(distill, "ask_model", lambda p: prompts.append(p) or json.dumps(answer))
    monkeypatch.setattr(sys, "argv", ["brain_distill.py", "--only", rel])
    assert distill.main() == 0
    assert f"- {DAY} 09:00 Final: MATH 101, B 204" in prompts[0]
    assert len(list((vault / "inbox").glob("*.md"))) == 1
    file_inbox(vault)
    assert f"- [ ] `{DAY}` 18:15: Final: MATH 303\n" in text(vault)


def test_filed_titles_are_read_from_distillations(vault, monkeypatch):
    add(vault, "A filed title")
    file_inbox(vault)
    monkeypatch.setattr(distill, "REPO", vault)
    assert distill.recent_context()[1] == ["A filed title"] == distill.all_titles()[:1]
