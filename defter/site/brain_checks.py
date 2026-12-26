"""The Brain tab's lists of corrected facts and big decisions, read from the ledgers that `brain facts` and
`brain decisions` keep in the vault."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from defter.site.record_search import identity_key
from defter.tools.brain import brain_decisions, brain_facts

checks = brain_facts.checks
Refused = checks.Refused
COMPILE = Path(brain_facts.__file__).resolve().parents[1] / "compile" / "compile_core.py"


def empty() -> dict:
    return {"entries": [], "last_run": "", "editable": False}


def note_path(path: str) -> str:
    """'notes/a/b.md' as the timeline stores it: 'a/b'. Filed records keep their folder."""
    return path.removeprefix("notes/").removesuffix(".md")


def note_links(conn: sqlite3.Connection, paths: set[str]) -> dict[str, str]:
    """Where each vault file opens in the Brain tab. Event ids change with every rebuild, so they are looked up here and
    never stored; a file that is not indexed (the profile's sources) has no link."""
    wanted = {note_path(p): p for p in paths}
    if not wanted:
        return {}
    rows = conn.execute(
        "SELECT e.id, e.external_id, s.kind, s.raw_path, json_extract(e.payload, '$.note_path') FROM event e "
        "JOIN source s ON s.id = e.source_id WHERE e.kind = 'brain_note' AND json_extract(e.payload, '$.note_path') IN "
        f"({','.join('?' * len(wanted))})", tuple(wanted)).fetchall()
    return {wanted[path]: f"#notes/{i}/{identity_key(kind, raw, ext)}" for i, ext, kind, raw, path in rows}


def bilingual(entry: dict, *keys: str) -> dict:
    """The ledger's English text and its `_tr` twin, named as the page's language picker wants them."""
    return {k: v for key in keys for k, v in ((f"{key}_en", entry.get(key, "")),
                                              (f"{key}_tr", entry.get(f"{key}_tr") or entry.get(key, "")))}


def read_facts(vault: Path, conn: sqlite3.Connection) -> dict:
    data = checks.load(vault, brain_facts.LEDGER)
    links = note_links(conn, {x["path"] for e in data["entries"] for x in
                              (*e["edits"], *e.get("statements", []), *([e["winner"]] if "winner" in e else []))})

    def place(x: dict) -> dict:
        return {**{k: x[k] for k in ("path", "day", "text", "old", "new") if k in x}, "link": links.get(x["path"])}

    entries = [{**{k: e.get(k) for k in ("id", "state", "at", "undone", "source")}, **bilingual(e, "fact", "why"),
                "edits": [place(x) for x in e["edits"]] if e["state"] != "unclear" else [],
                "statements": [place(x) for x in e.get("statements", [])],
                "winner": place(e["winner"]) if "winner" in e else None} for e in reversed(data["entries"])]
    return {"entries": entries, "last_run": data.get("last_run", ""), "editable": checks.editable(data)}


def undo_fact(vault: Path, entry_id: str) -> None:
    brain_facts.undo(vault, entry_id, COMPILE)


def mail_links(conn: sqlite3.Connection, refs: set[str]) -> dict[str, str]:
    if not refs:
        return {}
    rows = conn.execute("SELECT e.id, e.external_id, s.kind, s.raw_path FROM event e JOIN source s ON s.id = e.source_id "
                        f"WHERE e.kind = 'email' AND e.external_id IN ({','.join('?' * len(refs))})", tuple(refs)).fetchall()
    return {ext: f"#records/{i}/{identity_key(kind, raw, ext)}" for i, ext, kind, raw in rows}


def commit_link(evidence: dict) -> str | None:
    repo, sha = evidence.get("repo") or "", evidence["ref"]
    known = re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and re.fullmatch(r"[0-9a-f]{7,40}", sha)
    return f"https://github.com/{repo}/commit/{sha}" if known else None


def read_decisions(vault: Path, conn: sqlite3.Connection) -> dict:
    data = checks.load(vault, brain_decisions.LEDGER)
    evidence = [x for e in data["entries"] for x in e.get("evidence", [])]
    notes = note_links(conn, {e["record"] for e in data["entries"]} | {x["ref"] for x in evidence if x["type"] == "record"})
    mails = mail_links(conn, {x["ref"] for x in evidence if x["type"] == "mail"})

    def place(x: dict, replaced_by: str | None) -> dict:
        link = commit_link(x) if x["type"] == "commit" else (mails if x["type"] == "mail" else notes).get(x["ref"])
        return {"type": x["type"], "day": x["day"], "title": x["title"], "link": link,
                "replaces": x["ref"] == replaced_by}

    entries = [{**{k: e.get(k) for k in ("id", "date", "topic", "check", "verdict", "closed", "owner")},
                **bilingual(e, "title", "reason", "sign", "why"), "removed": bool(e.get("removed")),
                "link": notes.get(e["record"]),
                "evidence": [place(x, e.get("replaced_by")) for x in e.get("evidence", [])]}
               for e in sorted(data["entries"], key=lambda e: e["date"], reverse=True)]
    return {"entries": entries, "last_run": data.get("last_run", ""), "editable": checks.editable(data)}


def correct_decision(vault: Path, entry_id: str, **change) -> None:
    brain_decisions.correct(vault, entry_id, **change)


READ = {"corrections": read_facts, "decisions": read_decisions}
