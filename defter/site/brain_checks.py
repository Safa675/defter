"""The Brain tab's lists of corrected facts, read from the ledger that `brain facts` keeps in the vault."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from defter.site.record_search import identity_key
from defter.tools.brain import brain_facts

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
