"""Read the private home blood pressure ledger and summarize its readings."""

import csv
import re
from datetime import date, datetime
from itertools import groupby
from pathlib import Path
from zoneinfo import ZoneInfo

LEDGER = Path("notes/personal/fitness/blood-pressure.csv")
METRICS = ("systolic", "diastolic", "pulse")
REQUIRED = {"date", "systolic", "diastolic"}
SESSION_GAP_MINUTES = 15
MAX_READING = 300


def measurement(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,3}", raw) or not 1 <= int(raw) <= MAX_READING:
        raise ValueError("measurement out of range")
    return int(raw)


def read_rows(path: Path) -> list[dict]:
    try:
        source = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []

    readings = []
    with source:
        reader = csv.DictReader(source, strict=True)
        headers = reader.fieldnames or []
        if not REQUIRED.issubset(headers) or len(headers) != len(set(headers)):
            raise ValueError("invalid blood pressure ledger header")
        for row in reader:
            try:
                if None in row or any(row[key] is None for key in REQUIRED):
                    raise ValueError("unexpected number of fields")
                fields = {key: (value or "").strip() for key, value in row.items()}
                day = fields["date"]
                if date.fromisoformat(day).isoformat() != day:
                    raise ValueError("date must use YYYY-MM-DD")
                clock = fields.get("time", "")
                if clock and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
                    raise ValueError("time must use HH:MM")
                systolic = measurement(fields["systolic"])
                diastolic = measurement(fields["diastolic"])
                if systolic <= diastolic:
                    raise ValueError("systolic must exceed diastolic")
                pulse = fields.get("pulse", "")
                readings.append({
                    "date": day, "time": clock or None,
                    "systolic": systolic, "diastolic": diastolic,
                    "pulse": measurement(pulse) if pulse else None,
                    **{key: fields.get(key, "") for key in ("arm", "posture", "note", "source")},
                })
            except ValueError as exc:
                raise ValueError(f"invalid blood pressure ledger row {reader.line_num}") from exc
    return sorted(readings, key=lambda row: (row["date"], row["time"] or ""))


def averages(readings: list[dict]) -> dict:
    means = {}
    for key in METRICS:
        values = [row[key] for row in readings if row[key] is not None]
        means[key] = round(sum(values) / len(values), 1) if values else None
    return {"count": len(readings), **means}


def band(systolic: int, diastolic: int) -> str:
    if systolic >= 140 or diastolic >= 90:
        return "stage_2"
    if systolic >= 130 or diastolic >= 80:
        return "stage_1"
    return "elevated" if systolic >= 120 else "normal"


def session_groups(readings: list[dict]):
    """Group consecutive timed readings; keep untimed readings in one group."""
    start = 0
    previous = None
    for index, row in enumerate(readings):
        clock = row["time"]
        minutes = int(clock[:2]) * 60 + int(clock[3:]) if clock else None
        if index and minutes is not None and (previous is None or minutes - previous > SESSION_GAP_MINUTES):
            yield start, readings[start:index]
            start = index
        previous = minutes
    if readings:
        yield start, readings[start:]


def summarize(readings: list[dict], *, today: date | None = None) -> dict:
    today = today or datetime.now(ZoneInfo("Europe/Istanbul")).date()
    days = []
    offset = 0
    for day, group in groupby(readings, key=lambda row: row["date"]):
        rows = list(group)
        sessions = [{
            "first_reading": offset + start,
            "start_time": session[0]["time"],
            "end_time": session[-1]["time"],
            **averages(session),
        } for start, session in session_groups(rows)]
        days.append({"date": day, **averages(rows), "sessions": sessions})
        offset += len(rows)

    ages = [(today - date.fromisoformat(row["date"])).days for row in readings]
    latest = readings[-1] if readings else None
    return {
        "readings": readings,
        "days": days,
        "rolling": {f"{n}d": averages([row for row, age in zip(readings, ages) if 0 <= age < n])
                    for n in (7, 30)},
        "reference_band": band(latest["systolic"], latest["diastolic"]) if latest else None,
    }


def read(vault: Path) -> dict:
    return summarize(read_rows(vault / LEDGER))
