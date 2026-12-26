"""Connect CFV's actual schema/search to the second brain's capture and filing."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import runpy
import sqlite3
import subprocess
import tempfile
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote, unquote

from defter.timeline import db, search
from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.sources import calendar_ics

from . import changes, recall
from .life import ingest_life
from .maintenance import ROOT, TOOLS, module, run

FIXTURES = ROOT / "fixtures"
DEFAULT_DB = ROOT / "data/processed/cfv.sqlite"
DEFAULT_VAULT = ROOT / "data/vault"
DEFAULT_LIFE = ROOT / "data/private/life"
APPLICATION_ID = 0x42524149
EXCERPT_LIMIT = 600


class LookupResult(TypedDict):
    evidence: list[dict]
    missing_references: list[str]


def source(conn, kind: str, folder: Path, importer: str) -> Batch:
    """One directory per source: records an earlier refresh read from another path (a moved vault) are dropped."""
    batch = Batch(conn, kind, folder, importer)
    drop_other_snapshots(conn, kind, batch.source_id)
    return batch


def ingest_sessions(conn, folder: Path, source_name: str):
    extractor = runpy.run_path(str(TOOLS / "extract/brain_extract.py"))
    batch = source(conn, f"brain-sessions:{source_name}", folder, "brain-sessions@1")
    for path in sorted(folder.rglob("*.jsonl")):
        session = extractor["parse_codex"](path)
        if session is None:
            continue
        if session.started is None:
            raise ValueError(f"Session timestamp missing in {path.name}")
        text = "\n\n".join(t.text for t in session.turns if t.role == "user" and t.text)
        if not text:
            continue
        text, _ = extractor["redact"](text)
        batch.event(
            session.sid, "brain_session", session.started,
            title=text.splitlines()[0][:90], body=text,
            tz_offset_min=int(session.started.utcoffset().total_seconds() / 60),
            payload={"brain_ref": f"session:{source_name}:{session.sid}", "source_file": str(path.resolve())},
        )



def ingest_archive(conn, folder: Path, source_name: str):
    batch = source(conn, f"brain-archive:{source_name}", folder, "brain-archive@1")
    redact = module()["load_redactor"](folder)
    conversations = []
    for path in sorted(folder.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n") or "\n---\n" not in text:
            continue
        header, body = text[4:].split("\n---\n", 1)
        meta = {}
        for line in header.splitlines():
            key, separator, value = line.partition(": ")
            if separator:
                meta[key] = json.loads(value)
        if meta.get("type") == "conversation":
            conversations.append((path, meta, body))
    # Some harnesses reuse one session id for separate conversations; those are told apart by archive file.
    counts = Counter((meta["harness"], meta["session_id"]) for _, meta, _ in conversations)
    for path, meta, body in conversations:
        sid, harness = meta["session_id"], meta["harness"]
        identity = f"{harness}:{sid}" + (f":{path.stem}" if counts[harness, sid] > 1 else "")
        when = dt.datetime.fromisoformat(meta["started"])
        if when.utcoffset() is None:
            raise ValueError(f"Archive timestamp has no timezone: {path.name}")
        batch.event(
            identity, "brain_conversation", when,
            title=redact(meta["title"])[0], body=redact(body)[0],
            tz_offset_min=int(when.utcoffset().total_seconds() / 60),
            payload={"brain_ref": f"session:{source_name}:{identity}", "harness": harness,
                     "source_file": str(path.resolve()), "archive_path": archive_path(folder, path),
                     **({"model": meta["model"]} if meta.get("model") else {})},
        )


def archive_path(folder: Path, path: Path) -> str:
    """A conversation's path as distilled notes cite it: relative to the archive root, the folder's parent.

    brain-distill writes `auto-distill (conversations/…)` relative to that root, so current conversations read
    `conversations/…` and older exports `legacy/…`: the two never collide.
    """
    return (Path(folder.name) / path.relative_to(folder)).as_posix()


def yaml_scalar(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return value


def legacy_meta(header: str) -> dict:
    """Scalar fields of the older exports' YAML frontmatter; one level of nesting becomes `parent.key`."""
    meta, parent = {}, None
    for line in header.splitlines():
        key, separator, value = line.strip().partition(":")
        if not separator or line.lstrip().startswith("- "):
            continue
        if line.startswith((" ", "\t")):
            if parent:
                meta[f"{parent}.{key}"] = yaml_scalar(value.strip())
            continue
        parent = None if value.strip() else key
        if value.strip():
            meta[key] = yaml_scalar(value.strip())
    return meta


def ingest_legacy(conn, folder: Path, source_name: str = "legacy"):
    """Older conversation exports (Claude web, ChatGPT, Hermes, Cursor) with YAML frontmatter, cited by archive path."""
    batch = source(conn, f"brain-legacy:{source_name}", folder, "brain-legacy@1")
    redact = module()["load_redactor"](folder)
    for path in sorted(folder.rglob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if not text.startswith("---\n") or "\n---\n" not in text[3:]:
            continue
        header, body = text[4:].split("\n---\n", 1)
        meta = legacy_meta(header)
        if meta.get("type") != "conversation" or not body.strip():
            continue
        rel = path.relative_to(folder).with_suffix("").as_posix()
        stamp, day, basis = meta.get("updated_at"), meta.get("date", "")[:10], "updated_at"
        try:
            when, quality = dt.datetime.fromisoformat(stamp), "exact"
            if when.utcoffset() is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            day = None
        except (TypeError, ValueError):
            try:
                when, quality, basis = dt.datetime.combine(date.fromisoformat(day), dt.time(), dt.timezone.utc), "day", "date"
            except ValueError:
                day = dt.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
                when, quality, basis = dt.datetime.combine(date.fromisoformat(day), dt.time(), dt.timezone.utc), "day", "mtime"
        batch.event(
            f"path:{rel}", "brain_conversation", when, title=redact(meta.get("title") or path.stem)[0],
            body=redact(body)[0], time_quality=quality, day=day,
            payload={"brain_ref": f"session:{source_name}:{quote(rel, safe='/')}", "date_basis": basis,
                     "harness": meta.get("transcript_import.harness") or meta.get("source_tool") or "unknown",
                     "source_file": str(path.resolve()), "archive_path": archive_path(folder, path),
                     **({"model": meta["model"]} if meta.get("model") else {})},
        )


def split_note(text: str) -> tuple[dict, str]:
    """Return a note's top-level frontmatter fields and body; a file without frontmatter is all body."""
    if text.startswith("---\n") and "\n---\n" in text[3:]:
        header, body = text[4:].split("\n---\n", 1)
        meta = {}
        for line in header.splitlines():
            key, separator, value = line.partition(": ")
            if separator and not key.startswith((" ", "-")):
                meta[key.strip()] = value.strip()
        return meta, body
    return {}, text


def git_dates(vault: Path) -> dict[str, dt.datetime]:
    """Last commit time of each file under notes/, distillations/, files/, keyed by vault-relative path."""
    dirs = [d for d in ("notes", "distillations", "files") if (vault / d).is_dir()]
    if not dirs:
        return {}
    try:
        log = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-C", str(vault), "log", "--relative", "--format=%x00%cI",
             "--name-only", "--", *dirs], capture_output=True, text=True, check=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    dates, current = {}, None
    for line in log.splitlines():
        if line.startswith("\0"):
            current = dt.datetime.fromisoformat(line[1:])
        elif line and current:
            dates.setdefault(line, current)  # newest commit comes first
    return dates


def note_day(meta: dict, path: Path, committed: dt.datetime | None = None) -> tuple[date, str]:
    """Use the note's own date, then its last update, then its last git commit, then the file's modification day."""
    for key in ("date", "updated"):
        value = meta.get(key, "").strip("\"'")
        try:
            return date.fromisoformat(value[:10]), key
        except ValueError:
            continue
    if committed:
        return committed.date(), "git"
    return dt.datetime.fromtimestamp(path.stat().st_mtime).date(), "mtime"


def note_title(meta: dict, body: str, path: Path) -> str:
    title = meta.get("title", "")
    if title.startswith('"'):
        title = json.loads(title)
    if title:
        return title
    heading = next((line[2:].strip() for line in body.splitlines() if line.startswith("# ")), "")
    return heading or path.stem


DISTILLED_SOURCES = {"brain-distill", "distill"}
# brain-distill cites the conversation it read, relative to the archive root (see archive_path).
DISTILL_CITATION = re.compile(r"\bauto-distill(?:-history)? \((conversations/[^()\n]+?\.md)\)")


def note_origin(note_source: str | None) -> str | None:
    """Who wrote a log entry: brain-distill, a person by hand, or an agent during a session (any other source)."""
    if not note_source:
        return None
    if note_source in DISTILLED_SOURCES:
        return "distilled"
    return "manual" if note_source == "manual" else "agent"


def iter_vault_markdown(vault: Path):
    """Yield (path, note_path) for curated notes/, top-level distillations/, and top-level files/."""
    roots = (
        (vault / "notes", ""),
        (vault / "distillations", "distillations/"),
        (vault / "files", "files/"),
    )
    for base, prefix in roots:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            yield path, prefix + path.relative_to(base).with_suffix("").as_posix()


def ingest_notes(conn, vault: Path):
    """Index every Markdown note: dated distillations/log entries by their id, curated pages & file cards by path."""
    batch = source(conn, "brain-notes", vault, "brain-notes@1")
    redact = module()["load_redactor"](vault)
    commits = git_dates(vault)
    for path, rel in iter_vault_markdown(vault):
        meta, body = split_note(path.read_text(encoding="utf-8"))
        if not body.strip():
            continue
        committed = commits.get(path.relative_to(vault).as_posix())
        day, basis = note_day(meta, path, committed)
        if meta.get("id") and basis == "date":
            # Dated maintenance-log entry: its id is the stable reference other notes cite.
            external_id, ref = meta["id"], f"note:{meta['id']}"
        else:
            # Curated page (index, timeline, topic, personal): identified by its path in the vault.
            external_id, ref = f"path:{rel}", f"note:{quote(rel, safe='/')}"
        body, _ = redact(body)
        refs = re.findall(r"(?<!\w)(?:session|note|event):[A-Za-z0-9_.:%/@+-]+", body)
        note_kind = yaml_scalar(meta["kind"]).strip().lower() if meta.get("kind") else None
        topic = yaml_scalar(meta["topic"]).strip().lower() if meta.get("topic") else None
        note_source = yaml_scalar(meta["source"]).strip().lower() if meta.get("source") else None
        note_model = yaml_scalar(meta["model"]).strip() if meta.get("model") else None
        is_milestone = yaml_scalar(meta.get("milestone", "")).strip().lower() in ("true", "1", "yes")
        origin = note_origin(note_source)
        cited = DISTILL_CITATION.search(body) if origin == "distilled" else None
        payload = {
            "brain_ref": ref, "evidence_refs": refs, "date_basis": basis, "note_path": rel,
            "source_file": str(path.resolve()),
            **({"note_kind": note_kind} if note_kind else {}),
            **({"topic": topic} if topic else {}),
            **({"note_source": note_source, "note_origin": origin} if note_source else {}),
            **({"model": note_model} if note_model else {}),
            **({"source_conversation": cited[1]} if cited else {}),
            **({"milestone": True} if is_milestone else {}),
            **({"committed_utc": changes.utc(committed)} if committed else {}),
        }
        batch.event(
            external_id, "brain_note", dt.datetime.combine(day, dt.time(), dt.timezone.utc),
            title=redact(note_title(meta, body, path))[0], body=body, day=day.isoformat(), time_quality="day",
            payload=payload,
        )


def parse_milestones_yaml(text: str) -> dict[str, list[dict]]:
    """Minimal stdlib parser for optional notes/milestones.yaml (top-level `eras:` and `milestones:` lists)."""
    sections: dict[str, list[dict]] = {"eras": [], "milestones": []}
    section: str | None = None
    current: dict | None = None
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw.startswith((" ", "\t")) and stripped.endswith(":"):
            name = stripped[:-1].strip()
            section = name if name in sections else None
            current = None
            continue
        if section is None:
            continue
        if stripped.startswith("- "):
            current = {}
            sections[section].append(current)
            rest = stripped[2:].strip()
            if ":" in rest:
                k, _, v = rest.partition(":")
                current[k.strip()] = yaml_scalar(v.strip())
        elif current is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            current[k.strip()] = yaml_scalar(v.strip())
    return sections


def ingest_milestones(conn, vault: Path):
    """Ingest optional vault/notes/milestones.yaml into kind='milestone' and kind='era' events."""
    path = vault / "notes" / "milestones.yaml"
    if not path.is_file():
        return
    parsed = parse_milestones_yaml(path.read_text(encoding="utf-8", errors="replace"))
    batch = source(conn, "brain-milestones", path, "brain-milestones@1")
    redact = module()["load_redactor"](vault)
    seen_ids: set[str] = set()

    for idx, item in enumerate(parsed["milestones"]):
        raw_date = str(item.get("date") or "").strip()[:10]
        title = str(item.get("title") or "").strip()
        if not raw_date or not title:
            continue
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:36] or str(idx)
        ext_id = f"milestone:{day.isoformat()}:{slug}"
        if ext_id in seen_ids:
            ext_id = f"{ext_id}-{idx}"
        seen_ids.add(ext_id)
        summary = str(item.get("summary") or "").strip()
        category = str(item.get("category") or "personal").strip().lower()
        note_ref = str(item.get("note_ref") or "").strip() or None
        batch.event(
            ext_id, "milestone", dt.datetime.combine(day, dt.time(), dt.timezone.utc),
            title=redact(title)[0], body=redact(summary)[0] if summary else None,
            day=day.isoformat(), time_quality="day",
            payload={"category": category, "milestone": True, **({"note_ref": note_ref} if note_ref else {})},
        )

    for idx, item in enumerate(parsed["eras"]):
        raw_start = str(item.get("start") or "").strip()[:10]
        raw_end = str(item.get("end") or "").strip()[:10]
        title = str(item.get("title") or "").strip()
        if not raw_start or not title:
            continue
        try:
            start_day = date.fromisoformat(raw_start)
            end_day = date.fromisoformat(raw_end) if raw_end else None
        except ValueError:
            continue
        era_id = str(item.get("id") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or idx)
        ext_id = f"era:{era_id}"
        if ext_id in seen_ids:
            ext_id = f"{ext_id}-{idx}"
        seen_ids.add(ext_id)
        summary = str(item.get("summary") or "").strip()
        category = str(item.get("category") or "work").strip().lower()
        note_ref = str(item.get("note_ref") or "").strip() or None
        end_dt = dt.datetime.combine(end_day, dt.time(23, 59), dt.timezone.utc) if end_day else None
        batch.event(
            ext_id, "era", dt.datetime.combine(start_day, dt.time(), dt.timezone.utc),
            end=end_dt, title=redact(title)[0], body=redact(summary)[0] if summary else None,
            day=start_day.isoformat(), time_quality="day",
            payload={
                "era_id": era_id, "category": category,
                "end_date": end_day.isoformat() if end_day else None,
                **({"note_ref": note_ref} if note_ref else {}),
            },
        )


def _has_wal_state(path: Path) -> bool:
    for suffix in ("-wal", "-shm"):
        if Path(str(path) + suffix).exists():
            return True
    try:
        with open(path, "rb") as handle:
            header = handle.read(20)
        return len(header) == 20 and header[18:20] == b"\x02\x02"
    except FileNotFoundError:
        return False


def ensure_delete_journal(path: Path, timeout: float = 30.0) -> None:
    """Switch a live SQLite database out of WAL mode before os.replace().

    Replacing a WAL-mode database file while -wal/-shm sidecars exist or another connection
    maps them can replay stale WAL frames onto the new inode and corrupt the database.
    """
    if not path.exists() or not _has_wal_state(path):
        return
    with closing(sqlite3.connect(path, timeout=timeout)) as conn:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        mode = str(conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]).lower()
    if mode != "delete":
        raise RuntimeError(f"Refusing to replace WAL database while in use (journal_mode={mode}): {path}")


def connect_live_rw(path: Path, timeout: float = 30.0) -> sqlite3.Connection:
    """Open a live Defter database read-write under cfv.lock without enabling WAL mode."""
    conn = sqlite3.connect(path, timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        conn.execute("PRAGMA foreign_keys = ON")
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if mode == "wal":
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode = DELETE")
    except Exception:
        conn.close()
        raise
    return conn


def refresh(path: Path, vault: Path, calendars=(), sessions: Path | None = None, source_name="codex",
            archive: Path | None = None, now: dt.datetime | None = None, legacy: Path | None = None,
            life: Path | None = None):
    """Refresh selected sources in a staging copy, retaining all other CFV sources; log what changed at `now`.

    `life` is a folder of personal exports (WhatsApp chats, Takeout mail, calendar, contacts; see defter.life). Use it
    only on the machine that draws the CFV site: the VPS refresh must not get it.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", source_name):
        raise ValueError("Source name must be a short slug of letters, digits, '_' or '-'")
    path.parent.mkdir(parents=True, exist_ok=True)
    if sessions is not None and not sessions.is_dir():
        raise ValueError(f"Session directory does not exist: {sessions}")
    for folder, label in ((archive, "Archive"), (legacy, "Legacy archive"), (life, "Life folder")):
        if folder is not None and not folder.is_dir():
            raise ValueError(f"{label} directory does not exist: {folder}")
    with open(path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".sqlite", delete=False) as temporary:
            stage = Path(temporary.name)
        try:
            if path.exists():
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)) as old:
                    if not old.execute("SELECT name FROM sqlite_master WHERE name='event'").fetchone():
                        raise ValueError("Expected a CFV database. Rebuild the old synthetic demo with load.")
                    with closing(sqlite3.connect(stage)) as copy:
                        old.backup(copy)
            with closing(db.connect(stage)) as conn:
                conn.executescript(db.schema_sql())
                conn.executescript(recall.SCHEMA)
                conn.executescript(changes.SCHEMA)
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS brain_reference "
                    "(ref TEXT PRIMARY KEY, event_id INTEGER UNIQUE REFERENCES event(id) ON DELETE CASCADE)"
                )
                known_sources = changes.source_kinds(conn)
                with conn:
                    if calendars:
                        calendar_ics.ingest(conn, list(calendars))
                    if sessions is not None:
                        ingest_sessions(conn, sessions, source_name)
                    if archive is not None:
                        ingest_archive(conn, archive, source_name)
                    if legacy is not None:
                        ingest_legacy(conn, legacy)
                    if life is not None:
                        ingest_life(conn, life.resolve(), vault)
                    ingest_notes(conn, vault)
                    ingest_milestones(conn, vault)
                    conn.execute("INSERT OR REPLACE INTO meta VALUES ('brain_mode', 'private')")
                    conn.execute("DELETE FROM brain_reference")
                    conn.row_factory = sqlite3.Row
                    rows = conn.execute(
                        "SELECT e.*, s.kind AS source_kind, s.raw_path FROM event e "
                        "JOIN source s ON s.id=e.source_id"
                    )
                    refs = [(reference(row), row["id"]) for row in rows]
                    conn.executemany("INSERT INTO brain_reference VALUES (?, ?)", refs)
                    recall.index_passages(conn)
                    changes.record_changes(conn, now or dt.datetime.now(dt.timezone.utc), known_sources)
                conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                if conn.execute("PRAGMA foreign_key_check").fetchall():
                    raise ValueError("Source references failed validation")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode = DELETE")
            ensure_delete_journal(path)
            os.replace(stage, path)
        finally:
            stage.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                Path(str(stage) + suffix).unlink(missing_ok=True)


def load_demo(path: Path = DEFAULT_DB):
    if path.exists():
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                marker = conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                old_demo = "record" in tables
                mode = conn.execute("SELECT value FROM meta WHERE key='brain_mode'").fetchone() if "meta" in tables else None
                is_demo = marker and (old_demo or mode == ("synthetic",))
        except sqlite3.DatabaseError:
            is_demo = False
        if not is_demo:
            raise ValueError(f"Refusing to replace a non-demo file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        temporary = Path(temporary)
        vault = temporary / "vault"
        entry, text = (FIXTURES / "demo-decision.md").read_text().removeprefix("---\n").split("\n---\n", 1)
        meta = json.loads(entry)
        code = run(vault, [
            "add", "--kind", "decision", "--topic", "demo", "--title", meta["title"],
            "--context", "The owner reported changing the demo review schedule.",
            "--result", text.strip(), "--evidence", "session:codex:demo-review-update",
            "--date", "2026-10-30", "--source", "synthetic-demo",
        ])
        if code or run(vault, ["consolidate"]):
            raise ValueError("Demo memory consolidation failed")
        refresh(temporary / "cfv.sqlite", vault, [FIXTURES / "demo-calendar.ics"], FIXTURES)
        # Source identity must survive the temporary workspace used by the demo.
        with closing(sqlite3.connect(temporary / "cfv.sqlite")) as conn:
            conn.execute("UPDATE source SET raw_path='synthetic-demo-vault' WHERE kind='brain-notes'")
            rows = conn.execute("SELECT id, payload FROM event WHERE kind='brain_note'").fetchall()
            for event_id, encoded in rows:
                payload = json.loads(encoded)
                payload["source_file"] = str(FIXTURES / "demo-decision.md")
                conn.execute("UPDATE event SET payload=? WHERE id=?", (json.dumps(payload), event_id))
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('brain_mode', 'synthetic')")
            conn.commit()
        ensure_delete_journal(path)
        os.replace(temporary / "cfv.sqlite", path)


def reference(row):
    payload = json.loads(row["payload"] or "{}")
    if payload.get("brain_ref"):
        return payload["brain_ref"]
    identity = f"{row['source_kind']}:{row['raw_path']}"
    namespace = hashlib.sha256(identity.encode()).hexdigest()[:16]
    return f"event:{namespace}:{quote(row['external_id'], safe='')}"


def lookup(path: Path, topic: str, start: str | None = None, end: str | None = None) -> LookupResult:
    if not topic.strip() or len(topic) > 200:
        raise ValueError("Use a short search topic of 1 to 200 characters")
    if start:
        date.fromisoformat(start)
    if end:
        date.fromisoformat(end)
    if start and end and start > end:
        raise ValueError("The start date must be on or before the end date")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        hits = search.search(conn, topic, start=start, end=end, limit=12)
        conn.row_factory = sqlite3.Row
        results, missing = {}, []
        pending = []
        for hit in hits:
            row = conn.execute("SELECT ref FROM brain_reference WHERE event_id=?", (hit["id"],)).fetchone()
            if row:
                pending.append(row["ref"])
        for ref in pending:
            if ref in results or ref in missing:
                continue
            row = conn.execute(
                "SELECT e.*, s.raw_path FROM brain_reference r JOIN event e ON e.id=r.event_id "
                "JOIN source s ON s.id=e.source_id WHERE r.ref=? AND e.kind != 'dream'", (ref,)
            ).fetchone()
            if row is None:
                missing.append(ref)
                continue
            payload = json.loads(row["payload"] or "{}")
            refs = payload.get("evidence_refs", [])
            results[ref] = {
                "reference": ref, "kind": row["kind"], "timestamp": row["start_utc"],
                "title": row["title"], "excerpt": (row["body"] or "")[:EXCERPT_LIMIT],
                "source": payload.get("source_file") or row["raw_path"], "supports": refs,
                **({"model": payload["model"]} if payload.get("model") else {}),
            }
            if len(results) >= 48:
                break
            pending.extend(refs)
        return {"evidence": list(results.values()), "missing_references": missing}


class ReadResult(TypedDict):
    reference: str
    kind: str
    title: str | None
    timestamp: str
    path: str | None
    source: str | None
    model: str | None
    supports: list[str]
    text: str
    offset: int
    total_chars: int
    has_more: bool


def read(path: Path, reference: str, offset: int = 0, limit: int = 20000) -> ReadResult:
    """A record's full stored text by reference, or a note by its vault path (`topics/bilun`, `notes/topics/bilun.md`)."""
    wanted = reference.strip()
    if not wanted or len(wanted) > 500:
        raise ValueError("Use a reference from recall, lookup or delta")
    offset, limit = max(0, offset), max(1, min(limit, 50000))
    refs = [wanted]
    if wanted.startswith("note:"):
        refs.append("note:" + quote(unquote(wanted[5:]), safe="/"))
    note_path = unquote(wanted.removeprefix("note:").removeprefix("notes/").removesuffix(".md"))
    alt_paths = [note_path]
    if note_path.startswith("log/"):
        alt_paths.append("distillations/" + note_path[4:])
    elif note_path.startswith("distillations/"):
        alt_paths.append("log/" + note_path[14:])
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        query = ("SELECT r.ref, e.kind, e.title, e.start_utc, e.body, e.payload, s.raw_path FROM brain_reference r "
                 "JOIN event e ON e.id=r.event_id JOIN source s ON s.id=e.source_id WHERE e.kind != 'dream' AND ")
        row = conn.execute(query + "r.ref IN (?, ?)", (refs[0], refs[-1])).fetchone() or conn.execute(
            query + "e.kind='brain_note' AND json_extract(e.payload, '$.note_path') IN (?, ?)",
            (alt_paths[0], alt_paths[-1])).fetchone()
    if row is None:
        raise ValueError(f"No record for {reference!r}. Use a reference from recall, lookup or delta.")
    payload, body = json.loads(row["payload"] or "{}"), row["body"] or ""
    return {"reference": row["ref"], "kind": row["kind"], "title": row["title"], "timestamp": row["start_utc"],
            "path": payload.get("note_path"), "source": payload.get("source_file") or row["raw_path"],
            "model": payload.get("model"),
            "supports": payload.get("evidence_refs", []), "text": body[offset:offset + limit], "offset": offset,
            "total_chars": len(body), "has_more": offset + limit < len(body)}
