"""Strava bulk export: `activities.csv` into the timeline and into the vault's activity ledger.

Only the summary table is read. The route files next to it (GPX, FIT, TCX under `activities/`) are never opened,
so no GPS track is stored anywhere. Calories are Strava's own estimate.

The table has no published schema. It repeats some column names: the first "Distance" and "Elapsed Time" are what
the site shows (kilometres or miles, by account setting), the later ones are metres and seconds. Column names and
dates follow the account's language, and only the English ones are read. Dates are UTC.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import tempfile
from pathlib import Path

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ

from .export_files import export_files

SOURCE = "strava-export"
IMPORTER = "defter.strava@1"
EXPORT = re.compile(r"(^|/)activities[^/]*\.csv$", re.I)
LEDGER = Path("notes/personal/fitness/activities.csv")
LEDGER_COLUMNS = ("date", "start_time", "type", "name", "distance_km", "moving_time_s", "avg_pace_s_per_km",
                  "avg_hr", "max_hr", "elevation_m", "calories", "source", "note")
PACED = re.compile(r"run|walk|hike", re.I)
_DATE_FORMATS = ("%b %d, %Y, %I:%M:%S %p", "%d %b %Y, %H:%M:%S")


def _date(text: str, name: str) -> dt.datetime:
    text = " ".join(text.split())  # newer exports put a narrow no-break space before AM and PM
    for pattern in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, pattern).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"{name}: unknown date {text[:40]!r}. Set Strava's language to English (US) and request the "
                     "export again.")


def _number(text: str) -> float | None:
    try:
        value = float(text.replace(",", "").strip())
    except ValueError:
        return None
    return value if 0 <= value < 1e9 else None


def parse_activities(text: str, name: str = "activities.csv") -> list[dict]:
    """One dict per row of `activities.csv`; raises ValueError for a table this does not recognise."""
    rows = csv.reader(io.StringIO(text, newline=""))
    header = [column.strip().lower() for column in next(rows, [])]
    if not {"activity id", "activity date", "activity type"} <= set(header):
        raise ValueError(f"{name}: not a Strava activities.csv with English column names "
                         f"(columns start with: {', '.join(header[:4]) or 'nothing'}). Set Strava's language to "
                         "English (US) and request the export again.")

    def last(column: str) -> int | None:
        return len(header) - 1 - header[::-1].index(column) if column in header else None

    distances = [i for i, column in enumerate(header) if column == "distance"]
    columns = {
        "id": header.index("activity id"), "date": header.index("activity date"),
        "type": header.index("activity type"), "name": last("activity name"),
        # A single "Distance" column is in kilometres or miles and nothing says which, so it is left out.
        "distance_m": distances[-1] if len(distances) > 1 else None,
        "moving_s": last("moving time"), "elapsed_s": last("elapsed time"), "max_hr": last("max heart rate"),
        "avg_hr": last("average heart rate"), "elevation_m": last("elevation gain"), "calories": last("calories"),
    }
    out = []
    for row in rows:
        def cell(key: str) -> str:
            index = columns[key]
            return row[index].strip() if index is not None and index < len(row) else ""

        ident = cell("id")
        if not ident:
            continue
        if not ident.isdigit():
            raise ValueError(f"{name}: activity ID {ident[:20]!r} is not a number; the columns are not where expected")
        out.append({
            "id": ident, "start": _date(cell("date"), name), "type": cell("type") or "Workout",
            "name": cell("name"),
            **{key: _number(cell(key)) for key in
               ("distance_m", "moving_s", "elapsed_s", "max_hr", "avg_hr", "elevation_m", "calories")},
        })
    return out


def read_exports(folder: Path) -> list[dict] | None:
    """Activities of every export in the folder, the newest export winning; None when there is no export."""
    found, activities = False, {}
    for _, name, content in export_files(folder, EXPORT):
        found = True
        for activity in parse_activities(content.decode("utf-8-sig"), name):
            activities[activity["id"]] = activity
    if not found:
        if any(p.suffix.lower() == ".zip" for p in folder.iterdir()):
            raise ValueError("the zip holds no activities.csv; drop the Strava bulk export itself here")
        return None
    return sorted(activities.values(), key=lambda a: (a["start"], a["id"]))


def pace(activity: dict) -> int | None:
    """Seconds per kilometre, for activities on foot."""
    metres, seconds = activity["distance_m"], activity["moving_s"]
    if not metres or not seconds or not PACED.search(activity["type"]):
        return None
    return round(seconds / (metres / 1000))


def _clock(seconds: float) -> str:
    hours, rest = divmod(round(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def summary(activity: dict) -> str:
    """One readable line: type, distance, time, pace, heart rate."""
    parts = [activity["type"]]
    if activity["distance_m"]:
        parts.append(f"{activity['distance_m'] / 1000:.2f} km")
    if activity["moving_s"] or activity["elapsed_s"]:
        parts.append(_clock(activity["moving_s"] or activity["elapsed_s"]))
    if (seconds := pace(activity)) is not None:
        parts.append(f"{_clock(seconds)}/km")
    if activity["avg_hr"]:
        parts.append(f"HR {activity['avg_hr']:.0f}")
    return " · ".join(parts)


def ledger_row(activity: dict) -> dict:
    local = activity["start"].astimezone(DEFAULT_TZ)

    def whole(value):
        return "" if value is None else str(round(value))

    return {
        "date": local.date().isoformat(), "start_time": local.strftime("%H:%M"), "type": activity["type"],
        "name": activity["name"],
        "distance_km": f"{activity['distance_m'] / 1000:.2f}" if activity["distance_m"] else "",
        "moving_time_s": whole(activity["moving_s"] or activity["elapsed_s"]),
        "avg_pace_s_per_km": whole(pace(activity)), "avg_hr": whole(activity["avg_hr"]),
        "max_hr": whole(activity["max_hr"]), "elevation_m": whole(activity["elevation_m"]),
        "calories": whole(activity["calories"]), "source": activity["id"], "note": "",
    }


def write_ledger(vault: Path, activities: list[dict]) -> bool:
    """Merge the activities into the vault's ledger by Strava id. Rows from elsewhere, added columns and your
    `note` text are kept. Returns whether the file changed."""
    path = vault / LEDGER
    columns, rows = list(LEDGER_COLUMNS), []
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            present = reader.fieldnames or []
            if not {"date", "source"} <= set(present):
                raise ValueError(f"{LEDGER} exists but has no date and source columns; not overwriting it")
            columns = list(present) + [c for c in LEDGER_COLUMNS if c not in present]
            rows = list(reader)
    by_source = {row["source"]: row for row in rows if row.get("source")}
    for activity in activities:
        new = ledger_row(activity)
        old = by_source.get(new["source"])
        if old is None:
            rows.append(new)
        else:
            old.update({key: value for key, value in new.items() if key != "note"})
    rows.sort(key=lambda r: (r.get("date") or "", r.get("start_time") or "", r.get("source") or ""))
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, columns, restval="", extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    text = out.getvalue()
    if path.is_file() and path.read_text(encoding="utf-8-sig") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    os.chmod(tmp.name, 0o644)
    os.replace(tmp.name, path)
    return True


def ingest(conn, folder: Path, vault: Path | None = None) -> dict | None:
    activities = read_exports(folder)
    if activities is None:
        return None
    batch = Batch(conn, SOURCE, folder, IMPORTER)
    drop_other_snapshots(conn, SOURCE, batch.source_id)
    for activity in activities:
        start = activity["start"]
        seconds = activity["elapsed_s"] or activity["moving_s"]
        batch.event(
            activity["id"], "workout", start,
            end=start + dt.timedelta(seconds=seconds) if seconds else None,
            tz_offset_min=int(start.astimezone(DEFAULT_TZ).utcoffset().total_seconds() // 60),
            title=activity["name"] or activity["type"], body=summary(activity),
            payload={"source": "strava", "type": activity["type"], "distance_m": activity["distance_m"],
                     "moving_time_s": activity["moving_s"], "elapsed_time_s": activity["elapsed_s"],
                     "avg_pace_s_per_km": pace(activity), "avg_hr": activity["avg_hr"], "max_hr": activity["max_hr"],
                     "elevation_m": activity["elevation_m"], "calories_estimate": activity["calories"]},
        )
    stats = {"activities": batch.count}
    # BRAIN_REPO names the vault everywhere else; a refresh without it writes to the vault it was given.
    named = os.environ.get("BRAIN_REPO")
    target = Path(named).expanduser() if named else vault
    if target is not None and target.is_dir():
        stats["ledger_updated"] = write_ledger(target, activities)
    return stats
