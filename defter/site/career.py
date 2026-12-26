"""The Career tab: the private ledger, plus what mail and filed records add to it (rules in `defter.applications`)."""

import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from defter import applications
from defter.applications import WAITING, read_ledger, read_rows
from defter.site.record_search import email_text, source_key

FOLDER = Path("notes/personal/career")
SILENT_DAYS = 45      # an application this long without any news reads as "no reply"
POINTS = {"AA": 4.0, "BA": 3.5, "BB": 3.0, "CB": 2.5, "CC": 2.0, "DC": 1.5, "DD": 1.0, "FF": 0.0}
FAILED = {"FF", "NA"}
PARTIAL_DATE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")


def empty() -> dict:
    return {"updated": "", "path": [], "upcoming": [], "applications": [], "undone": [], "education": None, "mail": False}


def read_education(courses: list[dict], info: dict) -> dict | None:
    """Group courses by term and count the credits that were really earned: a failed course adds none."""
    if not courses and not info:
        return None
    official = {t["id"]: t for t in info.get("terms") or []}
    terms: dict[str, dict] = {}
    totals = {"passed": 0, "failed": 0, "in_progress": 0}
    for row in courses:
        ects, grade = int(row["ects"]), row["grade"].upper()
        state = "in_progress" if not grade else "failed" if grade in FAILED else "passed"
        totals[state] += ects
        term = terms.setdefault(row["term"], {"id": row["term"], "ects": 0, "earned": 0, "courses": []})
        term["ects"] += ects
        term["earned"] += ects if state == "passed" else 0
        term["courses"].append({"code": row["code"], "name_en": row["name_en"], "name_tr": row["name_tr"],
                                "ects": ects, "grade": grade, "state": state})
    for term in terms.values():
        graded = [(c["ects"], POINTS[c["grade"]]) for c in term["courses"] if c["grade"] in POINTS]
        weight = sum(e for e, _ in graded)
        stated = official.get(term["id"], {})
        term["gpa"] = stated.get("gpa", round(sum(e * p for e, p in graded) / weight, 2) if weight else None)
        term["cumulative"] = stated.get("cumulative")
    # A course failed once and passed later is not a retake any more.
    cleared = {c["code"] for t in terms.values() for c in t["courses"] if c["state"] != "failed"}
    retakes = [c for t in terms.values() for c in t["courses"] if c["state"] == "failed" and c["code"] not in cleared]
    return {**{k: v for k, v in info.items() if k != "terms"}, **totals, "retakes": retakes,
            "terms": list(terms.values())}


def read(vault: Path) -> dict:
    """What the owner's files say, before mail and filed records."""
    folder = vault / FOLDER
    try:
        info = json.loads((folder / "career.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        info = {}
    if not isinstance(info, dict):
        raise ValueError("invalid career.json")
    for item in info.get("path") or []:
        for key in ("start", "end"):
            if item.get(key) and not PARTIAL_DATE.fullmatch(item[key]):
                raise ValueError(f"invalid {key} in career.json: {item[key]}")
    return {
        "updated": info.get("updated", ""),
        "path": info.get("path") or [],
        "upcoming": info.get("upcoming") or [],
        "applications": read_ledger(folder / "applications.csv"),
        "undone": [],
        "mail": False,
        "education": read_education(read_rows(folder / "courses.csv", {"term", "code", "name_en", "name_tr", "ects", "grade"}),
                                    info.get("education") or {}),
        "mail_ignore": [str(t).casefold() for t in info.get("mail_ignore") or []],
    }


def _mails(conn: sqlite3.Connection, first: str, texts: dict[str, str]) -> list[dict]:
    out = []
    for row in conn.execute(
        """SELECT e.id, e.local_date, e.start_utc, e.title, e.body, e.payload, e.external_id, s.kind AS source_kind,
                  s.raw_path FROM event e JOIN source s ON s.id=e.source_id
           WHERE e.kind='email' AND e.local_date>=? GROUP BY s.kind, e.external_id, e.start_utc""", (first,)):
        payload = json.loads(row["payload"] or "{}")
        item = applications.mail(row["start_utc"], row["local_date"], row["title"], payload.get("from"), payload.get("to"),
                                 "", payload.get("direction") or "in", payload.get("thread"),
                                 href=f"#records/{row['id']}/{source_key(row)}")
        item["text"] = texts.get(item["key"]) or email_text(row["body"])
        out.append(item)
    return out


def _link_records(data: dict, conn: sqlite3.Connection) -> None:
    """Turn the id of a filed record into a link to it, when the database has the record already."""
    entries = [e for name in ("applications", "upcoming", "path") for e in data[name] if e.get("record")]
    ids = sorted({e["record"] for e in entries})
    links = {row["external_id"]: f"#notes/{row['id']}/{source_key(row)}" for row in conn.execute(
        f"""SELECT e.id, e.external_id, s.kind AS source_kind, s.raw_path FROM event e JOIN source s ON s.id=e.source_id
            WHERE e.kind='brain_note' AND e.external_id IN ({",".join("?" * len(ids))})""", ids)}  # noqa: S608
    for entry in entries:
        entry["href"] = links.get(entry.pop("record"), "")


def add_automatic(data: dict, conn: sqlite3.Connection, vault: Path, today: date, *, undone: dict | None = None,
                  texts: dict[str, str] | None = None) -> dict:
    """Add the applications, statuses, deadlines and path entries that mail and filed records show."""
    undone, ledger = undone or {}, data["applications"]
    first = applications.since(ledger, today)
    # The VPS copy holds no mail, so the page must not read its absence as "nobody wrote back".
    data["mail"] = conn.execute("SELECT 1 FROM event WHERE kind='email' LIMIT 1").fetchone() is not None
    records = applications.read_records(vault)
    data["applications"] = applications.build(ledger, _mails(conn, first, texts or {}), undone, data.pop("mail_ignore", []),
                                              [r for r in records if r["date"] >= first])
    for name, found in (("upcoming", applications.deadlines(records, data["upcoming"], data["applications"])),
                        ("path", applications.milestones(records, data["path"]))):
        for item in found:
            if item["auto"] in undone:
                data["undone"].append({"key": item["auto"], "title": item["title"], "date": item.get("date") or item["start"]})
            else:
                data[name].append(item)
    for app in data["applications"]:
        data["undone"].extend({"key": u["key"], "title": u["company"], "status": u["status"], "date": u["date"]}
                              for u in app.pop("undone", []))
        if app.get("removed"):
            data["undone"].append({"key": app["auto"], "title": app["company"], "date": app["date"]})
    data["applications"] = [a for a in data["applications"] if not a.pop("removed", False)]
    _link_records(data, conn)
    return data


def finish(data: dict, today: date) -> dict:
    """Mark silent applications and drop past deadlines; both depend on the day the page is opened."""
    data.pop("mail_ignore", None)
    apps = []
    for app in data["applications"]:
        mails = [{"date": m["date"], "title": m["title"], "href": m["href"]} for m in app["mails"]]
        last = max([app["date"]] + [m["date"] for m in mails])
        days = max(0, (today - date.fromisoformat(last)).days)
        status = app["status"]
        # A process the ledger itself calls open stays open; one read from mail goes silent like any other.
        if days > SILENT_DAYS and (status == "applied" or status == "in_process" and (app["auto"] or app["status_auto"])):
            status = "no_reply"
        apps.append({**{k: app[k] for k in ("date", "company", "role", "type", "group", "channel", "note", "auto", "status_auto")},
                     "status": status, "href": app.get("href", ""), "last": last, "days": days, "last_mail": mails[-1] if mails else None,
                     # An accepted programme needs no answer any more; a job offer does.
                     "open": status in WAITING or status == "offer" and app["group"] == "job"})
    data["applications"] = apps
    data["undone"].sort(key=lambda u: u["date"], reverse=True)
    data["upcoming"] = sorted((u for u in data["upcoming"] if not u.get("date") or u["date"] >= today.isoformat()),
                              key=lambda u: u.get("date") or "9999")
    data["undone"] = [u for u in data["undone"] if not u["key"].startswith("due:") or u["date"] >= today.isoformat()]
    return data
