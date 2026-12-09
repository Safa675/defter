"""Search the local timeline index and open the matching part of a source."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import unicodedata

from cfv.db import fold_tr
from cfv.search import fts_query

SOURCES = {
    "whatsapp": ("whatsapp",),
    "chat": ("brain_conversation", "brain_session"),
    "note": ("brain_note", "note"),
}
KINDS = tuple(kind for kinds in SOURCES.values() for kind in kinds)
PAGE_SIZE = 30
READ_SIZE = 12000
WORDS = re.compile(r"[^\W_]+")
SELECT = """SELECT e.id, e.kind, e.local_date, e.start_utc, e.tz_offset_min, e.time_quality,
                   e.title, e.body, e.payload, e.external_id, s.kind AS source_kind, s.raw_path
            FROM event e JOIN source s ON s.id=e.source_id"""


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


def source_key(row: sqlite3.Row) -> str:
    # CFV can reuse a numeric row ID after a refresh. Verify the source identity before opening it.
    identity = (row["source_kind"], row["raw_path"], row["external_id"])
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]


def summary(row: sqlite3.Row) -> dict:
    payload = json.loads(row["payload"] or "{}")
    stamp = dt.datetime.fromisoformat(row["start_utc"])
    local = stamp.astimezone(dt.timezone(dt.timedelta(minutes=row["tz_offset_min"] or 0)))
    return {
        "id": row["id"], "key": source_key(row), "kind": row["kind"],
        "day": row["local_date"], "time": None if row["time_quality"] == "day" else local.strftime("%H:%M"),
        "title": row["title"], "sender": payload.get("sender") if row["kind"] == "whatsapp" else None,
        "source": payload.get("source_file") or row["raw_path"],
        "reference": payload.get("brain_ref"),
    }


def find(conn: sqlite3.Connection, query: str, source: str, start: str, end: str, page: int) -> dict:
    terms = search_terms(query)
    kinds = KINDS if source == "all" else SOURCES[source]
    for day in (start, end):
        if day and dt.date.fromisoformat(day).isoformat() != day:
            raise ValueError("date")
    if page < 0 or page > 100000 or (start and end and start > end):
        raise ValueError("search filters")
    if not terms:
        return {"results": [], "next": None}

    where = ["event_fts MATCH ?", f"e.kind IN ({','.join('?' for _ in kinds)})"]
    args = [fts_query(" ".join(terms)), *kinds]
    for day, operator in ((start, ">="), (end, "<=")):
        if day:
            where.append(f"e.local_date {operator} ?")
            args.append(day)
    rows = conn.execute(
        SELECT + " JOIN event_fts ON event_fts.rowid=e.id WHERE " + " AND ".join(where)
        + " ORDER BY e.local_date DESC, e.start_utc DESC, e.id DESC LIMIT ? OFFSET ?",
        (*args, PAGE_SIZE + 1, page * PAGE_SIZE),
    ).fetchall()
    results = []
    for row in rows[:PAGE_SIZE]:
        text = row["body"] or ""
        hit = match_span(text, terms)
        if hit is None and (title_hit := match_span(row["title"] or "", terms)):
            parts = excerpt(row["title"], title_hit)
        else:
            parts = excerpt(text, hit)
        results.append({**summary(row), "preview": parts})
    return {"results": results, "next": page + 1 if len(rows) > PAGE_SIZE else None}


def read(conn: sqlite3.Connection, event_id: int, key: str, query: str, offset: int | None) -> dict | None:
    terms = search_terms(query)
    row = conn.execute(SELECT + " WHERE e.id=?", (event_id,)).fetchone()
    if row is None or row["kind"] not in KINDS or source_key(row) != key:
        return None
    body = row["body"] or ""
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
    return {
        **summary(row), "body": parts, "offset": offset, "end": end, "total": len(body),
        "prev": max(0, offset - READ_SIZE) if offset else None,
        "next": end if end < len(body) else None,
    }
