"""Mail overview, search, account sync status, and thread inspection for cfv-site."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from cfv.search import fts_query
from cfv_site.record_search import excerpt, match_span, search_terms, source_key

PAGE_SIZE = 30
THREAD_LIMIT = 50
SELECT = """SELECT e.id, e.kind, e.local_date, e.start_utc, e.tz_offset_min, e.time_quality,
                   e.title, e.body, e.payload, e.external_id, s.kind AS source_kind, s.raw_path
            FROM event e JOIN source s ON s.id=e.source_id"""


def _infer_provider(token: str | None, address: str) -> str:
    raw = (token or "").strip().lower()
    if not raw or raw == "gmail":
        return "gmail"
    if raw in ("proton", "proton-bridge", "bridge"):
        return "proton-bridge"
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if host == "imap.gmail.com":
        return "gmail"
    if host in ("127.0.0.1", "localhost", "::1") and parsed.port == 1143:
        return "proton-bridge"
    if "proton" in address.lower():
        return "proton-bridge"
    return "imap"


def _configured_accounts(life_dir: Path | None) -> dict[str, dict]:
    if life_dir is None or not life_dir.is_dir():
        return {}
    out: dict[str, dict] = {}
    accounts_file = life_dir / "gmail" / "accounts"
    if accounts_file.is_file():
        for line in accounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) in (2, 3) and "@" in parts[1]:
                label, addr = parts[0], parts[1].lower()
                provider = _infer_provider(parts[2] if len(parts) == 3 else None, addr)
                state_path = life_dir / "gmail" / addr / "state.json"
                last_fetch = None
                if state_path.is_file():
                    try:
                        last_fetch = json.loads(state_path.read_text(encoding="utf-8")).get("last_fetch")
                    except (OSError, ValueError):
                        last_fetch = None
                out[addr] = {"label": label, "provider": provider, "last_fetch": last_fetch}
    mail_dir = life_dir / "mail"
    if mail_dir.is_dir():
        for sub in sorted(mail_dir.iterdir()):
            if sub.is_dir() and "@" in sub.name:
                addr = sub.name.lower()
                out.setdefault(addr, {"label": addr.split("@")[0], "provider": "export", "last_fetch": None})
    return out


def _clean_snippet(body: str | None) -> str:
    if not body:
        return ""
    lines = body.splitlines()
    while lines and (lines[0].startswith("Kimden: ") or lines[0].startswith("Kime: ")):
        lines.pop(0)
    return "\n".join(lines).strip()


def _format_row(row: sqlite3.Row, terms: list[str] | None = None) -> dict:
    payload = json.loads(row["payload"] or "{}")
    stamp = dt.datetime.fromisoformat(row["start_utc"])
    local = stamp.astimezone(dt.timezone(dt.timedelta(minutes=row["tz_offset_min"] or 0)))
    snippet = _clean_snippet(row["body"])
    subject = row["title"] or ""
    if terms:
        hit = match_span(snippet, terms)
        if hit is not None:
            preview = excerpt(snippet, hit)
        elif (subj_hit := match_span(subject, terms)) is not None:
            preview = excerpt(subject, subj_hit)
        elif (from_hit := match_span(str(payload.get("from") or ""), terms)) is not None:
            preview = excerpt(str(payload.get("from") or ""), from_hit)
        elif (to_hit := match_span(str(payload.get("to") or ""), terms)) is not None:
            preview = excerpt(str(payload.get("to") or ""), to_hit)
        else:
            preview = excerpt(snippet, None)
    else:
        preview = ("", "", snippet[:220] + ("…" if len(snippet) > 220 else ""))
    return {
        "id": row["id"],
        "key": source_key(row),
        "account": payload.get("account") or "bilinmiyor",
        "direction": payload.get("direction") or "in",
        "day": row["local_date"],
        "time": None if row["time_quality"] == "day" else local.strftime("%H:%M"),
        "subject": subject or None,
        "from": payload.get("from"),
        "to": payload.get("to"),
        "labels": [x for x in (payload.get("labels") or []) if x not in ("ALL_MAIL",)],
        "thread": payload.get("thread"),
        "snippet": snippet,
        "preview": preview,
    }


def account_summaries(conn: sqlite3.Connection, life_dir: Path | None) -> list[dict]:
    configured = _configured_accounts(life_dir)
    db_rows = conn.execute(
        """SELECT COALESCE(json_extract(e.payload, '$.account'), 'bilinmiyor') AS account,
                  COUNT(*) AS total,
                  SUM(CASE WHEN json_extract(e.payload, '$.direction') = 'out' THEN 1 ELSE 0 END) AS out_count,
                  MIN(e.local_date) AS first_day,
                  MAX(e.local_date) AS last_day,
                  MAX(s.snapshot) AS last_snapshot
           FROM event e
           JOIN source s ON s.id = e.source_id
           WHERE e.kind = 'email'
           GROUP BY account
           ORDER BY total DESC, account ASC"""
    ).fetchall()
    by_account: dict[str, dict] = {}
    for row in db_rows:
        acct = str(row["account"]).lower() if "@" in str(row["account"]) else str(row["account"])
        by_account[acct] = {
            "total": int(row["total"] or 0),
            "out_count": int(row["out_count"] or 0),
            "first": row["first_day"],
            "last": row["last_day"],
            "last_snapshot": row["last_snapshot"],
        }

    ordered_keys = list(configured.keys()) + [a for a in by_account if a not in configured]
    result: list[dict] = []
    for acct in ordered_keys:
        cfg = configured.get(acct, {})
        stats = by_account.get(acct, {"total": 0, "out_count": 0, "first": None, "last": None, "last_snapshot": None})
        total = stats["total"]
        out_count = stats["out_count"]
        last_fetch = cfg.get("last_fetch") or stats["last_snapshot"]
        provider = cfg.get("provider") or ("proton-bridge" if "proton" in acct else "gmail")
        result.append({
            "account": acct,
            "label": cfg.get("label") or acct.split("@")[0],
            "provider": provider,
            "status": "connected" if (total > 0 or last_fetch) else "pending",
            "total": total,
            "in_count": total - out_count,
            "out_count": out_count,
            "first": stats["first"],
            "last": stats["last"],
            "last_fetch": last_fetch,
        })
    return result


def list_mail(conn: sqlite3.Connection, *, life_dir: Path | None, account: str = "", direction: str = "all",
              query: str = "", start: str = "", end: str = "", page: int = 0) -> dict:
    if direction not in ("all", "in", "out"):
        raise ValueError("direction")
    for day in (start, end):
        if day and dt.date.fromisoformat(day).isoformat() != day:
            raise ValueError("date")
    if page < 0 or page > 100000 or (start and end and start > end):
        raise ValueError("mail filters")
    terms = search_terms(query) if query.strip() else []

    joins = ""
    where = ["e.kind = 'email'"]
    args: list = []
    if terms:
        joins = " JOIN event_fts ON event_fts.rowid = e.id"
        where.append("event_fts MATCH ?")
        args.append(fts_query(" ".join(terms)))
    if account and account != "all":
        where.append("LOWER(COALESCE(json_extract(e.payload, '$.account'), '')) = ?")
        args.append(account.strip().lower())
    if direction in ("in", "out"):
        where.append("COALESCE(json_extract(e.payload, '$.direction'), 'in') = ?")
        args.append(direction)
    for day, op in ((start, ">="), (end, "<=")):
        if day:
            where.append(f"e.local_date {op} ?")
            args.append(day)

    clause = " AND ".join(where)
    total_matching = int(conn.execute(f"SELECT COUNT(*) FROM event e{joins} WHERE {clause}", args).fetchone()[0])
    rows = conn.execute(
        f"{SELECT}{joins} WHERE {clause} ORDER BY e.local_date DESC, e.start_utc DESC, e.id DESC LIMIT ? OFFSET ?",
        (*args, PAGE_SIZE + 1, page * PAGE_SIZE),
    ).fetchall()

    accounts_list = account_summaries(conn, life_dir)
    messages = [_format_row(row, terms) for row in rows[:PAGE_SIZE]]
    return {
        "accounts": accounts_list,
        "summary": {
            "total": sum(a["total"] for a in accounts_list),
            "in_count": sum(a["in_count"] for a in accounts_list),
            "out_count": sum(a["out_count"] for a in accounts_list),
            "accounts_connected": sum(1 for a in accounts_list if a["status"] == "connected"),
            "accounts_total": len(accounts_list),
        },
        "total_matching": total_matching,
        "messages": messages,
        "next": page + 1 if len(rows) > PAGE_SIZE else None,
    }


def read_mail(conn: sqlite3.Connection, event_id: int, key: str, query: str = "") -> dict | None:
    terms = search_terms(query) if query.strip() else []
    row = conn.execute(SELECT + " WHERE e.id = ?", (event_id,)).fetchone()
    if row is None or row["kind"] != "email" or source_key(row) != key:
        return None
    item = _format_row(row, terms)
    item["source"] = row["raw_path"]
    snippet = item["snippet"]
    hit = match_span(snippet, terms) if terms else None
    item["snippet_parts"] = (
        (snippet[:hit[0]], snippet[hit[0]:hit[1]], snippet[hit[1]:]) if hit is not None else (snippet, "", "")
    )
    thread_messages: list[dict] = []
    if item["thread"]:
        trows = conn.execute(
            SELECT + " WHERE e.kind = 'email'"
            " AND LOWER(COALESCE(json_extract(e.payload, '$.account'), '')) = ?"
            " AND json_extract(e.payload, '$.thread') = ?"
            " ORDER BY e.start_utc ASC, e.id ASC LIMIT ?",
            (item["account"].lower(), item["thread"], THREAD_LIMIT),
        ).fetchall()
        thread_messages = [_format_row(r) for r in trows]
    item["thread_messages"] = thread_messages
    return item
