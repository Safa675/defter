"""Read the private meal ledger and its current targets directly from the vault."""

import csv
import json
import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g")
BODY_METRICS = ("weight_kg", "waist_navel_cm", "waist_natural_cm")
OPTIONAL_TARGETS = ("weight_target_kg", "waist_target_cm")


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


def read_body(path: Path) -> list[dict]:
    try:
        f = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []
    seen: set[str] = set()
    rows: list[dict] = []
    with f:
        reader = csv.DictReader(f)
        if not {"date", *BODY_METRICS, "source", "note"}.issubset(reader.fieldnames or []):
            raise ValueError("invalid body ledger header")
        for row in reader:
            raw_date = (row.get("date") or "").strip()
            if not raw_date:
                continue
            day = date.fromisoformat(raw_date).isoformat()
            if day in seen:
                raise ValueError("duplicate body measurement date")
            values = {key: number(row.get(key)) for key in BODY_METRICS}
            if any(v == 0 for v in values.values()):
                raise ValueError("body measurement must be positive")
            if all(v is None for v in values.values()):
                continue
            seen.add(day)
            rows.append({
                "date": day,
                **values,
                "source": (row.get("source") or "").strip(),
                "note": (row.get("note") or "").strip(),
            })
    rows.sort(key=lambda r: r["date"])
    return rows


def read(vault: Path, *, now: datetime | None = None) -> dict:
    folder = vault / "notes/personal/fitness"
    with (folder / "macros-targets.json").open(encoding="utf-8") as f:
        config = json.load(f)
    targets = {key: number(config[key]) for key in
               ("kcal_min", "kcal_max", "maintenance_kcal", "protein_min_g", "protein_max_g")}
    if (None in targets.values() or targets["kcal_min"] > targets["kcal_max"]
            or targets["protein_min_g"] > targets["protein_max_g"]):
        raise ValueError("invalid targets")
    for key in OPTIONAL_TARGETS:
        if key in config and config[key] is not None and config[key] != "":
            val = number(config[key])
            if val is not None and val > 0:
                targets[key] = val

    try:
        grouped = read_rows(folder / "macros.csv")
    except FileNotFoundError:
        grouped = {}
    try:
        archive = read_rows(folder / "macros-history-meals.csv")
    except FileNotFoundError:
        archive = {}
    body = read_body(folder / "body.csv")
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
    phase = config.get("phase")
    return {"days": days, "body": body, "targets": targets, "today": today.isoformat(),
            "phase": phase.strip() if isinstance(phase, str) else "", "next_midnight": midnight.isoformat()}
