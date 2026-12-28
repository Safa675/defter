"""Read the private gym-progress ledgers: tape check-ins, lifts and labeled muscle estimates.

Three ledgers live beside the other fitness files in the vault:

* ``progress.csv``         one row per check-in day: optional photo file name and tape measures.
* ``lifts.csv``            one row per working set worth tracking; a best estimated 1RM is derived.
                           A suffix in parentheses marks a variation: ``Incline bench (~15°)`` is drawn on the
                           ``Incline bench`` chart as not comparable. ``(vücut ağırlığı)`` is shown in reps.
* ``muscle-estimates.csv`` hand-written estimates of lean-mass change with an explicit range.

An estimate is never a measurement: it keeps its range, its method and whether the range excludes zero,
so the page can say "cannot tell" instead of showing a bare number.
"""

import csv
import math
import os
import re
from datetime import date
from pathlib import Path

from defter.site import macros

FOLDER = Path("notes/personal/fitness")
CHECKINS = FOLDER / "progress.csv"
LIFTS = FOLDER / "lifts.csv"
ESTIMATES = FOLDER / "muscle-estimates.csv"
PHOTO_FOLDER = "gym-progress"
PHOTO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.(?:jpe?g|png|webp)", re.IGNORECASE)
PHOTO_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MAX_PHOTO_BYTES = 20 * 1024 * 1024
TAPE = ("arm_cm", "chest_cm", "thigh_cm", "shoulders_cm")
MAX_E1RM_REPS = 12  # Epley is unreliable on long sets, so those sets are listed but not trended.
BODY_MAX_GAP_DAYS = 7
MAX_ESTIMATE_KG = 50


def photo_dir(vault: Path) -> Path:
    """Photos stay outside the git vault: BRAIN_ASSETS, or the ``assets`` folder beside the vault."""
    assets = os.environ.get("BRAIN_ASSETS")
    return (Path(assets).expanduser() if assets else vault.parent / "assets") / PHOTO_FOLDER


def day(raw: str) -> str:
    if date.fromisoformat(raw).isoformat() != raw:
        raise ValueError("date must use YYYY-MM-DD")
    return raw


def number(raw: str, low: float, high: float) -> float:
    value = float(raw)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError("number out of range")
    return value


def optional_number(raw: str, low: float, high: float) -> float | None:
    return number(raw, low, high) if raw else None


def read_rows(path: Path, required: set[str], parse) -> list[dict]:
    try:
        source = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []
    rows = []
    with source:
        reader = csv.DictReader(source, strict=True)
        headers = reader.fieldnames or []
        if not required.issubset(headers) or len(headers) != len(set(headers)):
            raise ValueError(f"invalid {path.name} header")
        for row in reader:
            try:
                if None in row or any(row[key] is None for key in required):
                    raise ValueError("unexpected number of fields")
                rows.append(parse({key: (value or "").strip() for key, value in row.items()}))
            except ValueError as exc:
                raise ValueError(f"invalid {path.name} row {reader.line_num}") from exc
    return rows


def parse_checkin(fields: dict) -> dict:
    photo = fields.get("photo", "")
    if photo and not PHOTO_NAME.fullmatch(photo):
        raise ValueError("photo must be a plain image file name")
    comparable = fields.get("comparable", "").lower()
    if comparable not in {"", "yes", "no"}:
        raise ValueError("comparable must be yes, no or empty")
    return {
        "date": day(fields["date"]),
        "photo": photo or None,
        "comparable": None if not comparable else comparable == "yes",
        **{key: optional_number(fields.get(key, ""), 5, 300) for key in TAPE},
        "note": fields.get("note", ""),
    }


def read_checkins(path: Path) -> list[dict]:
    rows = read_rows(path, {"date"}, parse_checkin)
    if len({row["date"] for row in rows}) != len(rows):
        raise ValueError("duplicate check-in date")
    return sorted(rows, key=lambda row: row["date"])


def e1rm(weight_kg: float, reps: int) -> float | None:
    """Epley estimate of a one-rep max; a single is taken at face value."""
    if reps > MAX_E1RM_REPS:
        return None
    return round(weight_kg * (1 + reps / 30), 1) if reps > 1 else weight_kg


def parse_lift(fields: dict) -> dict:
    name = fields["lift"]
    if not name or len(name) > 40:
        raise ValueError("lift name must be 1-40 characters")
    weight = number(fields["weight_kg"], 1, 700)
    reps = int(number(fields["reps"], 1, 50))
    if reps != float(fields["reps"]):
        raise ValueError("reps must be a whole number")
    return {"date": day(fields["date"]), "lift": name, "weight_kg": weight, "reps": reps,
            "e1rm_kg": e1rm(weight, reps), "note": fields.get("note", "")}


def read_lifts(path: Path) -> list[dict]:
    rows = read_rows(path, {"date", "lift", "weight_kg", "reps"}, parse_lift)
    return sorted(rows, key=lambda row: (row["date"], row["lift"]))


def summarize_lifts(sets: list[dict]) -> list[dict]:
    """Per lift: the best estimated 1RM of each day, with first, best and latest points."""
    best_by_lift: dict[str, dict[str, float]] = {}
    for row in sets:
        if row["e1rm_kg"] is None:
            continue
        days = best_by_lift.setdefault(row["lift"], {})
        days[row["date"]] = max(days.get(row["date"], 0), row["e1rm_kg"])
    lifts = []
    for name, days in sorted(best_by_lift.items()):
        points = [{"date": d, "e1rm_kg": v} for d, v in sorted(days.items())]
        best = max(points, key=lambda p: (p["e1rm_kg"], p["date"]))
        lifts.append({"lift": name, "points": points, "first": points[0], "latest": points[-1], "best": best,
                      "change_kg": round(points[-1]["e1rm_kg"] - points[0]["e1rm_kg"], 1)})
    return lifts


def parse_estimate(fields: dict) -> dict:
    start, end = day(fields["from"]), day(fields["to"])
    if start > end:
        raise ValueError("estimate period must not end before it starts")
    change = number(fields["change_kg"], -MAX_ESTIMATE_KG, MAX_ESTIMATE_KG)
    low = number(fields["low_kg"], -MAX_ESTIMATE_KG, MAX_ESTIMATE_KG)
    high = number(fields["high_kg"], -MAX_ESTIMATE_KG, MAX_ESTIMATE_KG)
    if not low <= change <= high:
        raise ValueError("estimate must lie inside its own range")
    if not fields["method"] or len(fields["method"]) > 80:
        raise ValueError("an estimate needs a method of at most 80 characters")
    return {"from": start, "to": end, "change_kg": change, "low_kg": low, "high_kg": high,
            "resolved": low > 0 or high < 0, "method": fields["method"],
            "basis": fields.get("basis", ""), "note": fields.get("note", "")}


def read_estimates(path: Path) -> list[dict]:
    rows = read_rows(path, {"from", "to", "change_kg", "low_kg", "high_kg", "method"}, parse_estimate)
    return sorted(rows, key=lambda row: (row["to"], row["from"]))


def with_body(checkins: list[dict], body: list[dict]) -> list[dict]:
    """Attach the nearest scale and waist entry within a week, so a photo date carries its weight."""
    enriched = []
    for row in checkins:
        here = date.fromisoformat(row["date"])
        near = [(abs((date.fromisoformat(b["date"]) - here).days), b["date"], b) for b in body]
        near = [item for item in near if item[0] <= BODY_MAX_GAP_DAYS]
        match = min(near, key=lambda item: item[:2])[2] if near else None
        enriched.append({**row,
                         "weight_kg": match["weight_kg"] if match else None,
                         "waist_navel_cm": match["waist_navel_cm"] if match else None,
                         "body_date": match["date"] if match else None})
    return enriched


def read(vault: Path) -> dict:
    folder = vault / FOLDER
    photos = photo_dir(vault)
    checkins = with_body(read_checkins(vault / CHECKINS), macros.read_body(folder / "body.csv"))
    for row in checkins:
        row["photo_available"] = bool(row["photo"]) and (photos / row["photo"]).is_file()
    sets = read_lifts(vault / LIFTS)
    return {"checkins": checkins, "lifts": summarize_lifts(sets), "sets": sets,
            "estimates": read_estimates(vault / ESTIMATES)}


def read_photo(vault: Path, name: str) -> tuple[bytes, str] | None:
    """Return a ledger-sized image from the photo folder, or None for anything else."""
    if not PHOTO_NAME.fullmatch(name):
        return None
    folder = photo_dir(vault).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file() or path.stat().st_size > MAX_PHOTO_BYTES:
        return None
    return path.read_bytes(), PHOTO_TYPES[path.suffix.lower()]
