"""Read the private meal ledger and its current targets directly from the vault."""

import csv
import json
import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g")


def number(value):
    if value is None or value == "":
        return None
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("invalid nutrient")
    return result


def read_rows(path: Path) -> dict:
    grouped = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not {"date", "meal", "items", "note", "status", *NUTRIENTS}.issubset(reader.fieldnames or []):
            raise ValueError("invalid ledger header")
        for row in reader:
            if row["status"] not in {"eaten", "closed", "open"}:
                continue
            day = date.fromisoformat(row["date"]).isoformat()
            meal = None if row["meal"] == "day" else int(row["meal"])
            grouped[day].append({
                "meal": meal, "items": row["items"], "note": row["note"], "label": row.get("label", ""),
                "closed": row["status"] == "closed",
                **{key: number(row[key]) for key in NUTRIENTS},
            })

    return grouped


def read(vault: Path, *, now: datetime | None = None) -> dict:
    folder = vault / "notes/personal/fitness"
    with (folder / "macros-targets.json").open(encoding="utf-8") as f:
        config = json.load(f)
    targets = {key: number(config[key]) for key in
               ("kcal_min", "kcal_max", "maintenance_kcal", "protein_min_g", "protein_max_g")}
    if (None in targets.values() or targets["kcal_min"] > targets["kcal_max"]
            or targets["protein_min_g"] > targets["protein_max_g"]):
        raise ValueError("invalid targets")

    grouped = read_rows(folder / "macros.csv")
    try:
        archive = read_rows(folder / "macros-history-meals.csv")
    except FileNotFoundError:
        archive = {}
    zone = ZoneInfo("Europe/Istanbul")
    today = (now or datetime.now(zone)).astimezone(zone).date()
    midnight = datetime.combine(today + timedelta(days=1), time.min, zone)

    days = []
    for day, rows in sorted(grouped.items()):
        if len({r["meal"] for r in rows}) != len(rows) or (len(rows) > 1 and any(r["meal"] is None for r in rows)):
            raise ValueError("overlapping meal and day totals")
        rows.sort(key=lambda r: r["meal"] or 0)
        summary = rows[0]["meal"] is None
        totals = {}
        for key in NUTRIENTS:
            values = [r[key] for r in rows]
            totals[key] = None if None in values else round(sum(values), 3)
        meals = archive.get(day, []) if summary else rows
        if summary and meals:
            if any(m["meal"] is None for m in meals) or len({m["meal"] for m in meals}) != len(meals):
                raise ValueError("invalid historical meal sequence")
            meals.sort(key=lambda r: r["meal"])
        days.append({"date": day, **totals, "closed": date.fromisoformat(day) < today or rows[-1]["closed"],
                     "meals": meals, "note": rows[0]["note"] if summary else ""})
    return {"days": days, "targets": targets, "next_midnight": midnight.isoformat()}
