"""Tests for brain_rollup and the 3-tier vault layout (notes/, distillations/, files/)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from contextlib import closing
from pathlib import Path

from defter import store
from defter.site import record_search
from defter.timeline import db as cdb
from defter.tools.brain import brain_rollup


def _write_distillation(root: Path, eid: str, date: str, topic: str, title: str, result: str, kind: str = "fact"):
    p = root / "distillations" / date[:4] / f"{date}-{topic}-{eid}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        f"---\ntype: note\ntitle: \"{title}\"\nkind: {kind}\ntopic: {topic}\ndate: {date}\n"
        f"source: brain-distill\nid: {eid}\n---\n\n# {title}\n\n"
        f"- **Date:** {date} · **Topic:** {topic} · **Kind:** {kind}\n"
        f"- **Context:** test\n- **Decision/Result:** {result}\n- **Evidence:** none\n- **Next action:** none\n",
        encoding="utf-8",
    )
    return p


def test_collect_filters_meals_and_watermark(tmp_path):
    _write_distillation(tmp_path, "aaaaaaaaaa", "2026-12-10", "dating", "Old date", "Old result")
    _write_distillation(tmp_path, "bbbbbbbbbb", "2026-12-17", "dating", "New date", "Went well")
    _write_distillation(tmp_path, "cccccccccc", "2026-12-17", "fitness", "Dec 17 meal 1: 2 whey", "120 kcal")
    _write_distillation(tmp_path, "dddddddddd", "2026-12-17", "fitness", "110 kg incline PR", "Video verified")

    got = brain_rollup.collect_new_entries(tmp_path, since="2026-12-16", seen_ids={"aaaaaaaaaa"})
    assert list(got.keys()) == ["dating", "fitness"]
    assert [e["id"] for e in got["dating"]] == ["bbbbbbbbbb"]
    assert [e["id"] for e in got["fitness"]] == ["dddddddddd"]


def test_rollup_apply_inserts_before_next_action_and_patches_core(tmp_path):
    note = tmp_path / "notes" / "personal" / "dating.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Dating\n\nExisting history.\n\n## Next action\nKeep going.\n", encoding="utf-8")

    core = tmp_path / "core" / "src" / "60-personal.md"
    core.parent.mkdir(parents=True)
    core.write_text("## Personal life\n\n- **Dating.** Old dating status.\n- **Home.** Same room.\n", encoding="utf-8")

    _write_distillation(tmp_path, "1111111111", "2026-12-20", "dating", "4th date", "Kissed on 4th date", "event")
    wm = tmp_path / "wm.json"

    def fake_ai(prompt, model):
        assert "4th date" in prompt
        return {
            "bullets": ["**2026-12-20:** Kissed on 4th date."],
            "core_line": "Updated dating status as of 2026-12-20.",
        }

    ns = argparse.Namespace(since="", domain="", apply=True, commit=False, seed=False,
                            model="test", state=str(wm))
    rc = brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None,
                                 tmp_path / "no-compile.py", ai_fn=fake_ai)
    assert rc == 0

    note_txt = note.read_text(encoding="utf-8")
    assert "Existing history." in note_txt
    assert "## Rollup (" in note_txt
    assert note_txt.index("## Rollup (") < note_txt.index("## Next action")
    assert "- **2026-12-20:** Kissed on 4th date." in note_txt

    core_txt = core.read_text(encoding="utf-8")
    assert "- **Dating.** Updated dating status as of 2026-12-20." in core_txt
    assert "- **Home.** Same room." in core_txt

    # Re-running is a no-op because watermark recorded the id
    wm_data = json.loads(wm.read_text(encoding="utf-8"))
    assert "1111111111" in wm_data["seen_ids"]
    assert brain_rollup.collect_new_entries(tmp_path, since=wm_data["last_date"],
                                            seen_ids=set(wm_data["seen_ids"])) == {}


def test_store_ingests_three_tier_layout(tmp_path):
    import sqlite3

    (tmp_path / "notes" / "personal").mkdir(parents=True)
    (tmp_path / "notes" / "personal" / "dating.md").write_text("# Dating\n\nCurated page.\n", encoding="utf-8")
    _write_distillation(tmp_path, "2222222222", "2026-12-16", "dating", "Distilled atom", "Atomic result")
    (tmp_path / "files").mkdir(parents=True)
    (tmp_path / "files" / "cv-1234567890ab.md").write_text(
        "---\ntype: asset\ntitle: \"CV PDF\"\nsha256: 1234567890ab\n---\n\n# CV PDF\n\nOriginal file.\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "cfv.sqlite"
    store.refresh(db_path, tmp_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        active = record_search.find_notes(conn, "", "brain", "active", 0)["results"]
        log = record_search.find_notes(conn, "", "brain", "log", 0)["results"]
        files = record_search.find_notes(conn, "", "brain", "files", 0)["results"]
        assert [r["title"] for r in active] == ["Dating"]
        assert [r["title"] for r in log] == ["Distilled atom"]
        assert [r["title"] for r in files] == ["CV PDF"]
    # read() resolves top-level distillations/ AND legacy log/ prefix transparently
    rec = store.read(db_path, "note:2222222222")
    assert rec["title"] == "Distilled atom"
    assert rec["path"].startswith("distillations/")
    rec_by_path = store.read(db_path, rec["path"].replace("distillations/", "log/", 1))
    assert rec_by_path["title"] == "Distilled atom"


def _fake_agy(tmp_path, monkeypatch, *, signed_in: bool):
    """An `agy` on PATH that logs its arguments and, like the real one, takes the word after a bare -p as the prompt."""
    bindir, log = tmp_path / "bin", tmp_path / "agy-calls.jsonl"
    bindir.mkdir()
    exe = bindir / "agy"
    exe.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        "a = sys.argv[1:]\n"
        f"open({str(log)!r}, 'a').write(json.dumps(a) + '\\n')\n"
        "if a == ['login', '--status']:\n"
        f"    sys.exit({0 if signed_in else 1})\n"
        "if '-p' in a and a[a.index('-p') + 1].startswith('--'):\n"
        "    sys.exit(2)\n"
        "print(json.dumps({'bullets': ['**2026-12-20:** Fact.'], 'core_line': None}))\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    return lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def _apply(tmp_path):
    note = tmp_path / "notes" / "personal" / "dating.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Dating\n", encoding="utf-8")
    _write_distillation(tmp_path, "3333333333", "2026-12-20", "dating", "A date", "Went well", "event")
    wm = tmp_path / "wm.json"
    ns = argparse.Namespace(since="", domain="", apply=True, commit=False, seed=False,
                            model=brain_rollup.AI_MODEL, state=str(wm))
    rc = brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None, tmp_path / "no-compile.py")
    return rc, note, wm


def test_rollup_calls_agy_with_a_model_id_and_an_attached_prompt(tmp_path, monkeypatch):
    calls = _fake_agy(tmp_path, monkeypatch, signed_in=True)
    rc, note, wm = _apply(tmp_path)
    assert rc == 0 and "Fact." in note.read_text(encoding="utf-8") and wm.is_file()
    status, args = calls()
    assert status == ["login", "--status"]
    assert args[args.index("--model") + 1] == brain_rollup.AI_MODEL and " " not in brain_rollup.AI_MODEL
    assert args[-1].startswith("-p=") and "A date" in args[-1]


def test_rollup_skips_when_agy_is_signed_out_or_offline(tmp_path, monkeypatch, capsys):
    calls = _fake_agy(tmp_path, monkeypatch, signed_in=False)
    rc, note, wm = _apply(tmp_path)
    assert rc == 0 and "skipped" in capsys.readouterr().out
    assert calls() == [["login", "--status"]]  # never `agy -p`, which would open a sign-in tab
    assert note.read_text(encoding="utf-8") == "# Dating\n" and not wm.exists()  # the next run sees the entry again


def test_a_failed_page_is_retried_without_repeating_the_finished_ones(tmp_path):
    notes = {d: tmp_path / brain_rollup.DOMAINS[d][0] for d in ("dating", "home")}
    for d, note in notes.items():
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f"# {d}\n", encoding="utf-8")
    _write_distillation(tmp_path, "4444444444", "2026-12-19", "dating", "A date", "Went well", "event")
    _write_distillation(tmp_path, "5555555555", "2026-12-20", "home", "New lamp", "Bought a lamp", "event")
    wm = tmp_path / "wm.json"
    wm.write_text(json.dumps({"last_date": "2026-12-16", "seen_ids": ["0000000000"]}), encoding="utf-8")
    ns = argparse.Namespace(since="", domain="", apply=True, commit=False, seed=False, model="test", state=str(wm))
    asked: list[str] = []

    def run(quota_left: bool) -> int:
        def ai(prompt, model):
            dom = "home" if "Domain: home" in prompt else "dating"
            asked.append(dom)
            if dom == "home" and not quota_left:
                raise RuntimeError("quota reached")
            return {"bullets": [f"**2026-12-20:** {dom} bullet."], "core_line": None}
        return brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None,
                                       tmp_path / "no-compile.py", ai_fn=ai)

    assert run(quota_left=False) == 1
    state = json.loads(wm.read_text(encoding="utf-8"))
    assert state == {"last_date": "2026-12-16", "seen_ids": ["0000000000", "4444444444"]}

    assert run(quota_left=True) == 0
    assert asked == ["dating", "home", "home"]  # the finished page is not asked again
    assert notes["dating"].read_text(encoding="utf-8").count("dating bullet.") == 1
    assert notes["home"].read_text(encoding="utf-8").count("home bullet.") == 1
    state = json.loads(wm.read_text(encoding="utf-8"))
    assert state["last_date"] == dt.date.today().isoformat() and "5555555555" in state["seen_ids"]


def test_rollup_promotes_cross_topic_tier1_milestones_and_dedups(tmp_path):
    ms_path = tmp_path / "notes" / "milestones.yaml"
    ms_path.parent.mkdir(parents=True)
    ms_path.write_text(
        "eras:\n  - id: bilun\n    title: Bilun\n    start: 2026-05-16\n    category: work\n\n"
        "milestones:\n"
        "  - date: 2026-10-24\n"
        "    title: TALP Simulation Hackathon 1. lik\n"
        "    category: win\n"
        "    note_ref: note:timeline\n"
        "    summary: Kestrel Air ile 1. lik.\n",
        encoding="utf-8",
    )
    _write_distillation(tmp_path, "aaaaaaaa01", "2026-12-30", "bilun", "Bilun won TÜBİTAK BiGG 2026-2",
                        "Mükemmeliyet Mührü kazanıldı (1.35M TL / %3)", "event")
    _write_distillation(tmp_path, "aaaaaaaa02", "2026-12-30", "bilun", "BiGG stats note", "103 seals", "fact")
    _write_distillation(tmp_path, "aaaaaaaa03", "2026-12-30", "fitness", "Dec 30 meal 1: whey", "120 kcal", "event")
    _write_distillation(tmp_path, "aaaaaaaa04", "2026-12-30", "defter", "Merged PR #42 fix", "Minor fix", "event")

    cands = brain_rollup.collect_milestone_candidates(tmp_path)
    assert [c["id"] for c in cands] == ["aaaaaaaa01"]

    wm = tmp_path / "wm.json"
    prompts: list[str] = []

    def fake_ai(prompt, model):
        prompts.append(prompt)
        return {
            "milestones": [
                {
                    "date": "2026-12-30",
                    "title": "TÜBİTAK BiGG 2026-2 Mükemmeliyet Mührü",
                    "category": "win",
                    "note_ref": "note:timeline",
                    "summary": "Bilun PRODİS: Mükemmeliyet Mührü alındı (1,35M TL / %3).",
                },
                {
                    "date": "2026-10-24",
                    "title": "TALP Simulation Hackathon 1. lik",
                    "category": "win",
                    "note_ref": "note:timeline",
                    "summary": "Duplicate should be ignored.",
                },
                {
                    "date": "2026-12-30",
                    "title": "Bad category",
                    "category": "bogus",
                    "summary": "Should be ignored.",
                },
            ]
        }

    ns = argparse.Namespace(since="", domain="", apply=True, commit=False, seed=False,
                            model="test", state=str(wm))
    rc = brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None,
                                 tmp_path / "no-compile.py", ai_fn=fake_ai)
    assert rc == 0
    assert len(prompts) == 1 and "Bilun won TÜBİTAK BiGG 2026-2" in prompts[0]

    parsed = store.parse_milestones_yaml(ms_path.read_text(encoding="utf-8"))
    titles = [m["title"] for m in parsed["milestones"]]
    assert titles == ["TALP Simulation Hackathon 1. lik", "TÜBİTAK BiGG 2026-2 Mükemmeliyet Mührü"]
    assert parsed["milestones"][1]["summary"] == "Bilun PRODİS: Mükemmeliyet Mührü alındı (1,35M TL / %3)."

    # Second run sees no new candidates because milestone_seen_ids recorded aaaaaaaa01
    rc2 = brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None,
                                  tmp_path / "no-compile.py", ai_fn=fake_ai)
    assert rc2 == 0 and len(prompts) == 1


def test_rollup_domain_milestones_runs_only_milestone_pass(tmp_path):
    note = tmp_path / "notes" / "personal" / "dating.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Dating\n", encoding="utf-8")
    ms_path = tmp_path / "notes" / "milestones.yaml"
    ms_path.write_text("milestones:\n", encoding="utf-8")
    _write_distillation(tmp_path, "bbbbbbbb01", "2026-12-30", "dating", "Coffee date", "Good chat", "event")
    wm = tmp_path / "wm.json"
    calls = []

    def fake_ai(prompt, model):
        calls.append(prompt)
        return {"milestones": []}

    ns = argparse.Namespace(since="", domain="milestones", apply=True, commit=False, seed=False,
                            model="test", state=str(wm))
    rc = brain_rollup.cmd_rollup(ns, tmp_path, lambda s: (s, 0), lambda *a, **k: None,
                                 tmp_path / "no-compile.py", ai_fn=fake_ai)
    assert rc == 0 and len(calls) == 1 and "notes/milestones.yaml" in calls[0]
    assert note.read_text(encoding="utf-8") == "# Dating\n"
