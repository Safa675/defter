"""Read the private career ledger and match job applications to the mail that proves them."""

import csv
import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from defter.site.record_search import email_text, source_key

FOLDER = Path("notes/personal/career")
STATUSES = ("draft", "applied", "in_process", "offer", "answered", "rejected", "no_reply", "withdrawn")
WAITING = ("draft", "applied", "in_process")
SILENT_DAYS = 45      # an application this long without any mail reads as "no reply"
UNLISTED_DAYS = 60    # how far back to look for confirmations missing from the ledger
POINTS = {"AA": 4.0, "BA": 3.5, "BB": 3.0, "CB": 2.5, "CC": 2.0, "DC": 1.5, "DD": 1.0, "FF": 0.0}
FAILED = {"FF", "NA"}
PARTIAL_DATE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")

# Stored mail is the subject plus a short excerpt, so these match the opening lines of each kind of mail.
NOISE = re.compile(r"confirm your identity|verify your|one-time|password|job recommendations|"
                   r"profile .*(created|deleted)|hoş geldin", re.I)
REJECTED = re.compile(r"regret to inform|decided not to|not selected|(move|moving) forward with other|sorry to say|"
                      r"unfortunately|maalesef|olumsuz", re.I)
STEP = re.compile(r"assessment|interview|mülakat|teknik test|casebot|ingilizce testi", re.I)
RECEIVED = re.compile(r"application (was |has been )?(submitted|received|sent)|thank(s| you) for (applying|submitting|"
                      r"your application)|received your (application|cv)|başvurun(uz)? (tamam|alın)|başvurunu(zu)? aldık|"
                      r"your application (at|was|will)", re.I)


def empty() -> dict:
    return {"updated": "", "path": [], "upcoming": [], "applications": [], "unlisted": [], "education": None,
            "mail": False}


def _rows(path: Path, required: set[str]) -> list[dict]:
    try:
        f = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []
    with f:
        reader = csv.DictReader(f, strict=True)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"invalid {path.name} header")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"invalid {path.name} row {reader.line_num}")
            rows.append({k: v.strip() for k, v in row.items()})
        return rows


def read_applications(path: Path) -> list[dict]:
    out = []
    for row in _rows(path, {"date", "company", "role", "type", "status", "channel", "mail", "note"}):
        date.fromisoformat(row["date"])
        if not row["company"] or row["status"] not in STATUSES:
            raise ValueError(f"invalid application: {row['company'] or row['date']}")
        terms = [t.strip().casefold() for t in row.pop("mail").split("|") if t.strip()]
        out.append({**row, "terms": terms, "mails": [], "from_mail": False})
    return sorted(out, key=lambda a: a["date"], reverse=True)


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
        "applications": read_applications(folder / "applications.csv"),
        "unlisted": [],
        "mail": False,
        "education": read_education(_rows(folder / "courses.csv", {"term", "code", "name_en", "name_tr", "ects", "grade"}),
                                    info.get("education") or {}),
        "mail_ignore": [str(t).casefold() for t in info.get("mail_ignore") or []],
    }


def _signal(title: str, text: str) -> str:
    if REJECTED.search(f"{title}\n{text}"):
        return "rejected"
    if STEP.search(title):
        return "in_process"
    return "applied" if RECEIVED.search(f"{title}\n{text}") else ""


def attach_mail(data: dict, conn: sqlite3.Connection, today: date) -> dict:
    """Link each application to its mails and let newer mail correct a ledger status that lags behind."""
    ignore = data.pop("mail_ignore", [])
    apps = data["applications"]
    # The VPS copy holds no mail, so the page must not read its absence as "nobody wrote back".
    data["mail"] = conn.execute("SELECT 1 FROM event WHERE kind='email' LIMIT 1").fetchone() is not None
    since = min([a["date"] for a in apps] + [(today - timedelta(days=UNLISTED_DAYS)).isoformat()])
    recent = (today - timedelta(days=UNLISTED_DAYS)).isoformat()
    seen = set()
    for row in conn.execute(
        """SELECT e.id, e.local_date, e.start_utc, e.title, e.body, e.payload, e.external_id, s.kind AS source_kind,
                  s.raw_path FROM event e JOIN source s ON s.id=e.source_id
           WHERE e.kind='email' AND e.local_date>=? ORDER BY e.start_utc""", (since,)):
        title = row["title"] or ""
        if NOISE.search(title):
            continue
        haystack = f"{title}\n{row['payload'] or ''}".casefold()
        # The same company can appear twice: a mail belongs to the latest application sent before it.
        app = next((a for a in apps if a["date"] <= row["local_date"] and any(t in haystack for t in a["terms"])), None)
        if app is None and (row["local_date"] < recent or not RECEIVED.search(title)
                            or any(t in haystack for t in ignore)):
            continue
        payload = json.loads(row["payload"] or "{}")
        sender = str(payload.get("from") or "")
        identity = (row["start_utc"], title, sender)
        if identity in seen:  # one mail can sit in more than one mailbox
            continue
        seen.add(identity)
        mail = {"date": row["local_date"], "title": title, "from": sender.split("<")[0].strip(' "') or sender,
                "href": f"#records/{row['id']}/{source_key(row)}"}
        if app is None:
            data["unlisted"].append(mail)
            continue
        app["mails"].append(mail)
        if payload.get("direction") == "out":
            continue
        signal = _signal(title, email_text(row["body"]))
        promotes = ((signal == "applied" and app["status"] == "draft")
                    or (signal == "in_process" and app["status"] in ("draft", "applied"))
                    or (signal == "rejected" and app["status"] in (*WAITING, "answered", "no_reply")))
        if promotes:
            app["status"], app["from_mail"] = signal, True
    data["unlisted"].reverse()
    return data


def finish(data: dict, today: date) -> dict:
    """Mark silent applications and drop past deadlines; both depend on the day the page is opened."""
    data.pop("mail_ignore", None)
    for app in data["applications"]:
        app.pop("terms", None)
        app["last"] = max([app["date"]] + [m["date"] for m in app["mails"]])
        app["days"] = max(0, (today - date.fromisoformat(app["last"])).days)
        if app["status"] == "applied" and app["days"] > SILENT_DAYS:
            app["status"] = "no_reply"
        app["open"] = app["status"] in (*WAITING, "offer")
    data["upcoming"] = sorted((u for u in data["upcoming"] if not u.get("date") or u["date"] >= today.isoformat()),
                              key=lambda u: u.get("date") or "9999")
    return data
