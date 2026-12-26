"""Read the activity ledger (written by defter.strava, hand-editable) for the Fitness and Nutrition views."""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from defter.site.macros import number
from defter.strava import LEDGER
from defter.timeline.timeutil import DEFAULT_TZ

NUMBERS = ("distance_km", "moving_time_s", "avg_pace_s_per_km", "avg_hr", "max_hr", "elevation_m", "calories")


def read(vault: Path, *, now: dt.datetime | None = None) -> dict:
    today = (now or dt.datetime.now(DEFAULT_TZ)).astimezone(DEFAULT_TZ).date().isoformat()
    try:
        source = (vault / LEDGER).open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return {"activities": [], "today": today}
    rows = []
    with source:
        reader = csv.DictReader(source)
        if not {"date", "type", "source"} <= set(reader.fieldnames or []):
            raise ValueError("invalid activity ledger header")
        for row in reader:
            if not (row.get("date") or "").strip():
                continue
            rows.append({
                "date": dt.date.fromisoformat(row["date"].strip()).isoformat(),
                **{key: (row.get(key) or "").strip() for key in ("start_time", "type", "name", "note")},
                **{key: number((row.get(key) or "").strip()) for key in NUMBERS},
            })
    rows.sort(key=lambda r: (r["date"], r["start_time"]), reverse=True)
    return {"activities": rows, "today": today}
