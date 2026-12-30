"""Search the local timeline index and open the matching part of a source."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit

from defter.timeline.db import fold_tr
from defter.timeline.search import fts_query
from markdown_it import MarkdownIt
from markdown_it.token import Token

SOURCES = {
    "whatsapp": ("whatsapp",),
    "chat": ("brain_conversation", "brain_session"),
    "note": ("brain_note", "note", "keep_note"),
    "email": ("email",),
    "linkedin": ("linkedin", "linkedin_connection"),
    "instagram": ("instagram",),
}
KINDS = tuple(kind for kinds in SOURCES.values() for kind in kinds)
PAGE_SIZE = 30
READ_SIZE = 12000
WORDS = re.compile(r"[^\W_]+")
NOTE_MARKDOWN = MarkdownIt("js-default").disable("image")
TASK_RE = re.compile(r"^\[([ xX])\]\s+")
MAIL_CSS = re.compile(r"(?:[.#][\w-]+(?:\s*,\s*[.#][\w-]+)*\s*\{[^{}]*\}\s*){2,}"
                      r"(?:[.#][\w-]+\s*\{[^{}]*$)?")
SELECT = """SELECT e.id, e.kind, e.local_date, e.start_utc, e.tz_offset_min, e.time_quality,
                   e.title, e.body, e.payload, e.external_id, s.kind AS source_kind, s.raw_path
            FROM event e JOIN source s ON s.id=e.source_id"""
NOTE_SOURCES = {"all": SOURCES["note"], "brain": ("brain_note", "note"), "keep": ("keep_note",)}
# Filters on the log view: request parameter -> (payload field, allowed values; None for any short value).
NOTE_FILTERS = {
    "origin": ("$.note_origin", ("distilled", "agent", "manual")),
    "kind": ("$.note_kind", ("decision", "fact", "preference", "event", "lesson", "todo")),
    "topic": ("$.topic", None),
    "conversation": ("$.source_conversation", None),
}
FACETS = ("origin", "kind", "topic")
LINKED_NOTES = 5
TODO_PATH = "personal/lists/todo"  # the owner's own list: it has its own page (todo.py), not a place among the notes
IS_LOG = "(COALESCE(json_extract(e.payload, '$.note_path'), '') LIKE 'distillations/%' OR COALESCE(json_extract(e.payload, '$.note_path'), '') LIKE 'log/%')"
IS_FILE = "COALESCE(json_extract(e.payload, '$.note_path'), '') LIKE 'files/%'"
HARNESS_RE = re.compile(r"^[a-z0-9._-]{1,80}$")
HARNESS_SQL = (
    "COALESCE("
    "NULLIF(lower(json_extract(e.payload, '$.harness')), ''), "
    "CASE "
    "WHEN json_extract(e.payload, '$.archive_path') LIKE 'conversations/%/%' "
    "THEN lower(substr(substr(json_extract(e.payload, '$.archive_path'), 15), 1, "
    "instr(substr(json_extract(e.payload, '$.archive_path'), 15), '/') - 1)) "
    "WHEN json_extract(e.payload, '$.archive_path') LIKE 'legacy/%' THEN 'legacy' "
    "WHEN json_extract(e.payload, '$.brain_ref') LIKE 'session:%:%' "
    "AND lower(substr(json_extract(e.payload, '$.brain_ref'), 9, "
    "instr(substr(json_extract(e.payload, '$.brain_ref'), 9), ':') - 1)) NOT IN ('archive', 'legacy') "
    "THEN lower(substr(json_extract(e.payload, '$.brain_ref'), 9, "
    "instr(substr(json_extract(e.payload, '$.brain_ref'), 9), ':') - 1)) "
    "ELSE 'other' END)"
)
DISTILLED_CTE = (
    "WITH dist AS ("
    "SELECT json_extract(payload, '$.source_conversation') AS path, count(*) AS cnt "
    "FROM event WHERE kind = 'brain_note' "
    "AND (COALESCE(json_extract(payload, '$.note_path'), '') LIKE 'distillations/%' "
    "OR COALESCE(json_extract(payload, '$.note_path'), '') LIKE 'log/%') "
    "AND json_extract(payload, '$.source_conversation') IS NOT NULL "
    "GROUP BY path)"
)
SELECT_CHAT = (
    "SELECT e.id, e.kind, e.local_date, e.start_utc, e.tz_offset_min, e.time_quality, "
    "e.title, e.body, e.payload, e.external_id, s.kind AS source_kind, s.raw_path, "
    "COALESCE(d.cnt, 0) AS distilled_count "
    "FROM event e JOIN source s ON s.id=e.source_id "
    "LEFT JOIN dist d ON d.path = json_extract(e.payload, '$.archive_path')"
)
MODERN_TURN = re.compile(r"^\*\*(user|assistant)\*\*(?:\s*·\s*([^\n]+?))?\s*$", re.M)
LEGACY_TURN = re.compile(r"^\*\*(User|Assistant)\*\*(?:\s*\(([^)]+)\))?:\s*", re.M)
TOOL_LINE = re.compile(r"^-\s+`([^`]+)`(?:\s+[—–-]\s*(.*))?$")


def conversation_harness(payload: dict) -> str:
    harness = (payload.get("harness") or "").strip().lower()
    if harness:
        return harness
    ap = payload.get("archive_path") or ""
    if ap.startswith("conversations/"):
        parts = ap.split("/")
        if len(parts) >= 3 and parts[1]:
            return parts[1].lower()
    if ap.startswith("legacy/"):
        return "legacy"
    ref = payload.get("brain_ref") or ""
    if ref.startswith("session:"):
        parts = ref.split(":")
        if len(parts) >= 3 and parts[1] and parts[1].lower() not in ("archive", "legacy"):
            return parts[1].lower()
    return "other"


def conversation_preview_text(body: str, title: str | None) -> str:
    """Readable plain-text snippet for browsing conversations when no search query is active."""
    text = (body or "").lstrip("\n")
    heading, sep, rest = text.partition("\n")
    if sep and heading.startswith("# ") and title and heading[2:].strip() == title.strip():
        text = rest.lstrip("\n")
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if MODERN_TURN.match(line) or TOOL_LINE.match(line):
            continue
        line = LEGACY_TURN.sub("", line).strip()
        if not line:
            continue
        line = re.sub(r"^#+\s+", "", line).replace("**", "")
        lines.append(line)
        if sum(len(x) for x in lines) >= 320:
            break
    return " ".join(lines) or text


def parse_conversation_turns(chunk: str, title: str | None, offset: int) -> list[dict] | None:
    """Split a conversation chunk into structured user/assistant/tools turns when turn markers exist."""
    text = chunk
    if offset == 0:
        stripped = text.lstrip("\n")
        heading, sep, rest = stripped.partition("\n")
        if sep and heading.startswith("# ") and title and heading[2:].strip() == title.strip():
            text = rest.lstrip("\n")
    matches = list(MODERN_TURN.finditer(text))
    if not matches:
        matches = list(LEGACY_TURN.finditer(text))
    if not matches:
        return None
    turns: list[dict] = []
    leading = text[:matches[0].start()].strip()
    if leading:
        turns.append({"role": "continuation", "time": "", "html": NOTE_MARKDOWN.render(leading)})
    for i, m in enumerate(matches):
        role = m.group(1).lower()
        stamp = (m.group(2) or "").strip()
        end_pos = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        content = text[m.end():end_pos].strip()
        if not content:
            continue
        non_empty = [ln.strip() for ln in content.splitlines() if ln.strip()]
        if role == "assistant" and non_empty and all(TOOL_LINE.match(ln) for ln in non_empty):
            tool_items = [ln[2:].strip() for ln in non_empty]
            if turns and turns[-1]["role"] == "tools":
                turns[-1]["lines"].extend(tool_items)
            else:
                turns.append({"role": "tools", "time": stamp, "lines": tool_items})
            continue
        turns.append({"role": role, "time": stamp, "html": NOTE_MARKDOWN.render(content)})
    return turns or None


def search_terms(query: str) -> list[str]:
    if len(query) > 200:
        raise ValueError("query length")
    return WORDS.findall(unicodedata.normalize("NFC", query))


def normalized(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", fold_tr(text).lower())
                   if not unicodedata.combining(c))


def match_span(text: str, terms: list[str]) -> tuple[int, int] | None:
    """Find a contiguous phrase if present, otherwise the most specific matched word.

    Offsets come from the original string, even for accented text and emoji.
    """
    prefixes = [normalized(term) for term in terms]
    if not prefixes:
        return None
    best = None
    specificity = 0
    phrase_start = None
    matched = 0
    for word in WORDS.finditer(text):
        token = normalized(word[0])
        if token.startswith(prefixes[matched]):
            if matched == 0:
                phrase_start = word.start()
            matched += 1
            if matched == len(prefixes):
                return phrase_start, word.end()
        else:
            matched = int(token.startswith(prefixes[0]))
            phrase_start = word.start() if matched else None
        for prefix in prefixes:
            if len(prefix) > specificity and token.startswith(prefix):
                best, specificity = word.span(), len(prefix)
    return best


def excerpt(text: str, hit: tuple[int, int] | None, width: int = 260) -> tuple[str, str, str]:
    if hit is None:
        return "", "", text[:width] + ("…" if len(text) > width else "")
    a, b = hit
    start = max(0, a - width // 3)
    end = max(start + width, b)
    return ("…" if start else "") + text[start:a], text[a:b], text[b:end] + ("…" if end < len(text) else "")


def identity_key(source_kind: str, raw_path: str, external_id: str) -> str:
    return hashlib.sha256(json.dumps((source_kind, raw_path, external_id)).encode()).hexdigest()[:24]


def source_key(row: sqlite3.Row) -> str:
    return identity_key(row["source_kind"], row["raw_path"], row["external_id"])


def email_text(body: str | None) -> str:
    lines = (body or "").splitlines()
    while lines and lines[0].startswith(("Kimden: ", "Kime: ")):
        lines.pop(0)
    # Older exports sometimes included a stylesheet in the indexed excerpt.
    return MAIL_CSS.sub("", "\n".join(lines)).strip()


def summary(row: sqlite3.Row) -> dict:
    payload = json.loads(row["payload"] or "{}")
    stamp = dt.datetime.fromisoformat(row["start_utc"])
    local = stamp.astimezone(dt.timezone(dt.timedelta(minutes=row["tz_offset_min"] or 0)))
    item = {
        "id": row["id"], "key": source_key(row), "kind": row["kind"],
        "day": row["local_date"], "time": None if row["time_quality"] == "day" else local.strftime("%H:%M"),
        "title": row["title"], "sender": payload.get("sender") if row["kind"] in ("whatsapp", "linkedin", "instagram") else None,
        "source": payload.get("source_file") or row["raw_path"],
        "reference": payload.get("brain_ref"),
    }
    if row["kind"] == "email":
        item.update({name: payload.get(name) for name in ("account", "from", "to")})
        item["sender"] = payload.get("to" if payload.get("direction") == "out" else "from")
    if row["kind"] == "keep_note":
        item.update({key: payload.get(key) for key in ("pinned", "archived", "imported_day", "has_edit_date")})
    if row["kind"] == "brain_note":
        item.update({key: payload.get(key) for key in ("note_origin", "note_kind", "topic")})
        if payload.get("pinned"):
            item["pinned"] = True
        if payload.get("note_path"):
            item["note_path"] = payload["note_path"]
            if payload["note_path"] == TODO_PATH:
                item["todo"] = True
    if row["kind"] in SOURCES["chat"]:
        item["harness"] = conversation_harness(payload)
        if payload.get("model"):
            item["model"] = payload["model"]
        if "distilled_count" in row.keys():
            item["distilled_count"] = int(row["distilled_count"] or 0)
    return item


def find(conn: sqlite3.Connection, query: str, source: str, start: str, end: str, page: int) -> dict:
    kinds = KINDS if source == "all" else SOURCES[source]
    for day in (start, end):
        if day and dt.date.fromisoformat(day).isoformat() != day:
            raise ValueError("date")
    if start and end and start > end:
        raise ValueError("search filters")
    return _find(conn, query, kinds, page, start=start, end=end)


def find_notes(conn: sqlite3.Connection, query: str, source: str, view: str, page: int,
               filters: dict[str, str] | None = None) -> dict:
    """List notes in one view. The log view also takes NOTE_FILTERS and, on its first page, returns facet counts."""
    if view not in ("active", "files", "archive", "log"):
        raise ValueError("note view")
    filters = {name: value for name, value in (filters or {}).items() if value not in ("", "all")}
    for name, value in filters.items():
        allowed = NOTE_FILTERS[name][1] if name in NOTE_FILTERS else ()
        if view != "log" or len(value) > 300 or (allowed is not None and value not in allowed):
            raise ValueError("note filter")
    result = _find(conn, query, NOTE_SOURCES[source], page, note_view=view, filters=filters)
    terms = search_terms(query)
    if page == 0 and (terms or not query.strip()):
        kinds = NOTE_SOURCES[source]
        join, where, args = _where(kinds, terms, view, filters)
        result["total"] = conn.execute(f"SELECT count(*) FROM event e{join} WHERE {' AND '.join(where)}",
                                       args).fetchone()[0]
        if view == "log":
            result["facets"] = facets(conn, kinds, terms, filters)
    if "conversation" in filters:
        result["conversation"] = conversation_for(conn, filters["conversation"])
    return result


def _chat_where(terms, harness: str, distilled: str, start: str, end: str):
    kinds = SOURCES["chat"]
    where = [f"e.kind IN ({','.join('?' for _ in kinds)})"]
    args: list = list(kinds)
    join = ""
    if terms:
        join = " JOIN event_fts ON event_fts.rowid=e.id"
        where.append("event_fts MATCH ?")
        args.append(fts_query(" ".join(terms)))
    if harness:
        where.append(f"{HARNESS_SQL} = ?")
        args.append(harness)
    if distilled == "yes":
        where.append("COALESCE(d.cnt, 0) > 0")
    elif distilled == "no":
        where.append("COALESCE(d.cnt, 0) = 0")
    for day, operator in ((start, ">="), (end, "<=")):
        if day:
            where.append(f"e.local_date {operator} ?")
            args.append(day)
    return join, where, args


def find_conversations(conn: sqlite3.Connection, query: str = "", harness: str = "all",
                       distilled: str = "all", start: str = "", end: str = "", page: int = 0) -> dict:
    """List or search AI conversations, newest first, with harness and distilled-status filters."""
    if page < 0 or page > 100000:
        raise ValueError("page")
    for day in (start, end):
        if day and dt.date.fromisoformat(day).isoformat() != day:
            raise ValueError("date")
    if start and end and start > end:
        raise ValueError("search filters")
    harness_val = "" if harness in ("", "all") else harness.strip().lower()
    if harness_val and not HARNESS_RE.match(harness_val):
        raise ValueError("harness")
    distilled_val = "" if distilled in ("", "all") else distilled.strip().lower()
    if distilled_val not in ("", "yes", "no"):
        raise ValueError("distilled")
    terms = search_terms(query)
    if not terms and query.strip():
        empty = {"results": [], "next": None}
        if page == 0:
            empty["total"] = 0
            empty["facets"] = {"harness": [], "distilled": []}
        return empty
    join, where, args = _chat_where(terms, harness_val, distilled_val, start, end)
    sort = "e.local_date DESC, e.start_utc DESC, e.id DESC"
    rows = conn.execute(
        f"{DISTILLED_CTE} {SELECT_CHAT}{join} WHERE {' AND '.join(where)} ORDER BY {sort} LIMIT ? OFFSET ?",
        (*args, PAGE_SIZE + 1, page * PAGE_SIZE),
    ).fetchall()
    results = []
    for row in rows[:PAGE_SIZE]:
        item = summary(row)
        raw_body = row["body"] or ""
        if terms:
            text = raw_body
            hit = match_span(text, terms)
            if hit is None:
                title = item.get("title") or ""
                if (title_hit := match_span(title, terms)) is not None:
                    text, hit = title, title_hit
        else:
            text = conversation_preview_text(raw_body, item.get("title"))
            hit = None
        results.append({**item, "preview": excerpt(text, hit)})
    out = {"results": results, "next": page + 1 if len(rows) > PAGE_SIZE else None}
    if page == 0:
        out["total"] = conn.execute(
            f"{DISTILLED_CTE} SELECT count(*) FROM event e "
            f"LEFT JOIN dist d ON d.path = json_extract(e.payload, '$.archive_path'){join} "
            f"WHERE {' AND '.join(where)}",
            args,
        ).fetchone()[0]
        h_join, h_where, h_args = _chat_where(terms, "", distilled_val, start, end)
        h_rows = conn.execute(
            f"{DISTILLED_CTE} SELECT {HARNESS_SQL} AS value, count(*) FROM event e "
            f"LEFT JOIN dist d ON d.path = json_extract(e.payload, '$.archive_path'){h_join} "
            f"WHERE {' AND '.join(h_where)} GROUP BY value ORDER BY count(*) DESC, value",
            h_args,
        ).fetchall()
        d_join, d_where, d_args = _chat_where(terms, harness_val, "", start, end)
        d_rows = conn.execute(
            f"{DISTILLED_CTE} SELECT CASE WHEN COALESCE(d.cnt, 0) > 0 THEN 'yes' ELSE 'no' END AS value, count(*) "
            f"FROM event e LEFT JOIN dist d ON d.path = json_extract(e.payload, '$.archive_path'){d_join} "
            f"WHERE {' AND '.join(d_where)} GROUP BY value",
            d_args,
        ).fetchall()
        out["facets"] = {
            "harness": [{"value": v, "count": c} for v, c in h_rows],
            "distilled": [{"value": v, "count": c} for v, c in d_rows],
        }
    return out


def _where(kinds, terms, note_view, filters, start="", end=""):
    where = [f"e.kind IN ({','.join('?' for _ in kinds)})"]
    args = list(kinds)
    join = ""
    if terms:
        join = " JOIN event_fts ON event_fts.rowid=e.id"
        where.append("event_fts MATCH ?")
        args.append(fts_query(" ".join(terms)))
    is_archived = "COALESCE(json_extract(e.payload, '$.archived'), 0) = 1"
    if note_view == "active":
        where.extend([f"NOT ({IS_LOG})", f"NOT ({IS_FILE})", f"NOT ({is_archived})",
                      "COALESCE(json_extract(e.payload, '$.note_path'), '') != ?"])
        args.append(TODO_PATH)
    elif note_view == "files":
        where.extend(["e.kind='brain_note'", IS_FILE])
    elif note_view == "archive":
        where.extend(["e.kind='keep_note'", is_archived])
    elif note_view == "log":
        where.extend(["e.kind='brain_note'", IS_LOG])
    for name, value in filters.items():
        where.append(f"json_extract(e.payload, '{NOTE_FILTERS[name][0]}') = ?")
        args.append(value)
    for day, operator in ((start, ">="), (end, "<=")):
        if day:
            where.append(f"e.local_date {operator} ?")
            args.append(day)
    return join, where, args


def facets(conn, kinds, terms, filters) -> dict:
    """Counts for each log filter's values, under every other filter (a value's count is what choosing it shows)."""
    out = {}
    for name in FACETS:
        join, where, args = _where(kinds, terms, "log", {k: v for k, v in filters.items() if k != name})
        field = NOTE_FILTERS[name][0]
        rows = conn.execute(
            f"SELECT json_extract(e.payload, '{field}') AS value, count(*) FROM event e{join} "
            f"WHERE {' AND '.join(where)} AND json_extract(e.payload, '{field}') IS NOT NULL "
            "GROUP BY value ORDER BY count(*) DESC, value",
            args,
        ).fetchall()
        out[name] = [{"value": value, "count": count} for value, count in rows]
    return out


def _find(conn, query, kinds, page, *, start="", end="", note_view=None, filters=None):
    if page < 0 or page > 100000:
        raise ValueError("page")
    terms = search_terms(query)
    if not terms and (query.strip() or note_view is None):
        return {"results": [], "next": None}
    filters = filters or {}
    join, where, args = _where(kinds, terms, note_view, filters, start, end)
    sort = "e.local_date DESC, e.start_utc DESC, e.id DESC"
    if note_view == "active":
        sort = "COALESCE(json_extract(e.payload, '$.pinned'), 0) DESC, " + sort
    rows = conn.execute(
        SELECT + join + " WHERE " + " AND ".join(where) + " ORDER BY " + sort + " LIMIT ? OFFSET ?",
        (*args, PAGE_SIZE + 1, page * PAGE_SIZE),
    ).fetchall()
    results = []
    for row in rows[:PAGE_SIZE]:
        item = summary(row)
        text = row["body"] or ""
        if row["kind"] == "email":
            text = email_text(text)
        elif row["kind"] in NOTE_SOURCES["brain"]:
            text = re.sub(r"^#+\s+|^[-*] ", "", text, flags=re.M).replace("**", "")
        hit = match_span(text, terms)
        if hit is None:
            for field in ("title", "from", "to"):
                value = item.get(field) or ""
                if (field_hit := match_span(value, terms)) is not None:
                    text, hit = value, field_hit
                    break
        results.append({**item, "preview": excerpt(text, hit)})
    return {"results": results, "next": page + 1 if len(rows) > PAGE_SIZE else None}


def find_row(conn: sqlite3.Connection, event_id: int, key: str, kinds: tuple[str, ...]) -> sqlite3.Row | None:
    """The record a link names, among `kinds`. The key is its identity; the row ID is only a shortcut to it.

    A refresh re-inserts records under new IDs, so a page listed before one holds IDs that are gone or reused.
    """
    row = conn.execute(SELECT + " WHERE e.id=?", (event_id,)).fetchone()
    if row is not None and row["kind"] in kinds and source_key(row) == key:
        return row
    conn.create_function("record_key", 3, identity_key, deterministic=True)
    return conn.execute(
        SELECT + f" WHERE e.kind IN ({','.join('?' for _ in kinds)})"
                 " AND record_key(s.kind, s.raw_path, e.external_id) = ?",
        (*kinds, key),
    ).fetchone()


def task_tokens(text: str) -> tuple[list[Token], list[tuple[int, int, bool]]]:
    """Parse Markdown and return (tokens, [(list_item_token_idx, source_line, checked), ...])."""
    tokens = NOTE_MARKDOWN.parse(text)
    tasks: list[tuple[int, int, bool]] = []
    for i, tok in enumerate(tokens):
        if tok.type != "list_item_open" or i + 2 >= len(tokens):
            continue
        if tokens[i + 1].type != "paragraph_open" or tokens[i + 2].type != "inline":
            continue
        children = tokens[i + 2].children or []
        if not children or children[0].type != "text":
            continue
        m = TASK_RE.match(children[0].content)
        if not m:
            continue
        line = tok.map[0] if tok.map else -1
        tasks.append((i, line, m.group(1).lower() == "x"))
    return tokens, tasks


def task_keys(tokens: list[Token], tasks: list[tuple[int, int, bool]]) -> list[str]:
    """A short name for each task's text, ticked or not, so that a page can say which item it means."""
    return [hashlib.sha256(TASK_RE.sub("", tokens[i + 2].content, count=1).encode()).hexdigest()[:12]
            for i, _line, _checked in tasks]


def render_note_markdown(text: str, *, interactive_tasks: bool = False) -> str:
    """Render Markdown to HTML, turning `- [ ]` / `- [x]` items into checkboxes."""
    tokens, tasks = task_tokens(text)
    if not tasks:
        return NOTE_MARKDOWN.renderer.render(tokens, NOTE_MARKDOWN.options, {})
    disabled = "" if interactive_tasks else " disabled"
    keys = task_keys(tokens, tasks)
    for idx, (li_idx, _line, checked) in enumerate(tasks):
        tokens[li_idx].attrJoin("class", "md-task")
        if checked:
            tokens[li_idx].attrJoin("class", "md-task-done")
        inline = tokens[li_idx + 2]
        first = inline.children[0]
        first.content = TASK_RE.sub("", first.content, count=1)
        chk = " checked" if checked else ""
        open_html = Token("html_inline", "", 0)
        open_html.content = (
            f'<label class="md-task-label">'
            f'<input type="checkbox" data-task-index="{idx}" data-task-key="{keys[idx]}"{chk}{disabled}>'
            f'<span class="md-task-text">'
        )
        close_html = Token("html_inline", "", 0)
        close_html.content = "</span></label>"
        inline.children = [open_html, *inline.children, close_html]
    return NOTE_MARKDOWN.renderer.render(tokens, NOTE_MARKDOWN.options, {})


def editable_note_path(vault, note_path: str | None):
    """Resolve a curated note inside `vault/notes/*.md`, or None if read-only / out of bounds."""
    if vault is None or not note_path or not isinstance(note_path, str):
        return None
    rel = note_path.strip()
    if (not rel or rel.startswith(("/", "distillations/", "log/", "files/"))
            or "\0" in rel or ".." in rel.split("/")):
        return None
    notes_root = (vault / "notes").resolve()
    candidate = (notes_root / f"{rel}.md").resolve()
    if not candidate.is_relative_to(notes_root) or candidate.suffix != ".md":
        return None
    return candidate if candidate.is_file() else None


def read(conn: sqlite3.Connection, event_id: int, key: str, query: str, offset: int | None, *, vault=None,
         newer: dict | None = None) -> dict | None:
    """One chunk of a record. `newer` holds columns that replace the indexed ones, for a note edited since."""
    terms = search_terms(query)
    row = find_row(conn, event_id, key, KINDS)
    if row is None:
        return None
    if newer:
        row = {**dict(row), **newer}
    body = email_text(row["body"]) if row["kind"] == "email" else row["body"] or ""
    hit = match_span(body, terms)
    if offset is None:
        offset = max(0, (hit[0] if hit else 0) - 400)
        # Include the start of the line when it is near the match.
        line = body.rfind("\n", max(0, offset - 120), offset)
        if line != -1:
            offset = line + 1
    if offset < 0 or offset > len(body):
        raise ValueError("offset")
    end = min(offset + READ_SIZE, len(body))
    if hit and offset <= hit[0] < end:
        a, b = hit
        parts = body[offset:a], body[a:min(b, end)], body[min(b, end):end]
    else:
        parts = body[offset:end], "", ""
    item = {
        **summary(row), "body": parts, "offset": offset, "end": end, "total": len(body),
        "prev": max(0, offset - READ_SIZE) if offset else None,
        "next": end if end < len(body) else None,
    }
    payload = json.loads(row["payload"] or "{}")
    if row["kind"] in NOTE_SOURCES["brain"]:
        editable = row["kind"] == "brain_note" and editable_note_path(vault, payload.get("note_path")) is not None
        if editable:
            item["editable"] = True
        content = body[offset:end]
        if offset == 0:
            stripped = content.lstrip("\n")
            heading, _, rest = stripped.partition("\n")
            if heading.startswith("# ") and heading[2:].strip() == row["title"]:
                content = rest
        item["html"] = render_note_markdown(content, interactive_tasks=editable and offset == 0 and end == len(body))
        if payload.get("source_conversation"):
            item["source_conversation"] = {"path": payload["source_conversation"],
                                           "record": conversation_for(conn, payload["source_conversation"])}
    elif row["kind"] in SOURCES["chat"]:
        if payload.get("archive_path"):
            item["distilled_notes"] = distilled_from(conn, payload["archive_path"])
        turns = parse_conversation_turns(body[offset:end], row["title"], offset)
        if turns:
            item["turns"] = turns
    elif row["kind"] == "keep_note":
        item["labels"] = payload.get("labels", [])
        item["items"] = payload.get("items", [])
        original = payload.get("original") or ""
        parsed = urlsplit(original)
        if parsed.scheme == "https" and parsed.netloc == "keep.google.com" and parsed.fragment.startswith("NOTE/"):
            item["original"] = original
    return item


def conversation_for(conn: sqlite3.Connection, path: str) -> dict | None:
    """The indexed conversation at an archive path (as a distilled note cites it), or None if it is not indexed."""
    row = conn.execute(
        SELECT + " WHERE e.kind='brain_conversation' AND json_extract(e.payload, '$.archive_path') = ? ORDER BY e.id",
        (path,),
    ).fetchone()
    return None if row is None else {key: summary(row)[key] for key in ("id", "key", "title", "day")}


def distilled_from(conn: sqlite3.Connection, path: str) -> dict:
    """The newest LINKED_NOTES notes distilled from the conversation at an archive path, and how many there are."""
    where = (" WHERE e.kind='brain_note' AND json_extract(e.payload, '$.source_conversation') = ? AND " + IS_LOG)
    total = conn.execute("SELECT count(*) FROM event e" + where, (path,)).fetchone()[0]
    rows = conn.execute(SELECT + where + " ORDER BY e.local_date DESC, e.start_utc DESC, e.id DESC LIMIT ?",
                        (path, LINKED_NOTES)).fetchall() if total else []
    return {"path": path, "total": total, "items": [summary(row) for row in rows]}
