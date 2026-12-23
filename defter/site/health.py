"""Read longitudinal bloodwork (labs.csv), clinical records (clinical.json), and health PDFs."""

import csv
import json
import math
import os
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

FOLDER = Path("notes/personal/health")
LABS_CSV = FOLDER / "labs.csv"
CLINICAL_JSON = FOLDER / "clinical.json"
ASSETS_SUBDIR = "health"
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,160}\.(?:pdf|jpe?g|png|webp)", re.IGNORECASE)
FILE_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
MAX_FILE_BYTES = 30 * 1024 * 1024
PANEL_ORDER = (
    "hormones",
    "cbc_iron",
    "metabolic_kidney",
    "lipids",
    "liver",
    "thyroid",
    "micronutrients",
    "inflammation",
    "serology",
    "urinalysis",
    "other",
)
REQUIRED_LAB_COLS = {"date", "panel", "marker", "value"}


def assets_dir(vault: Path) -> Path:
    assets = os.environ.get("BRAIN_ASSETS")
    return (Path(assets).expanduser() if assets else vault.parent / "assets") / ASSETS_SUBDIR


def _opt_float(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _file_exists(folder: Path, name: str | None) -> bool:
    if not name or not FILE_NAME.fullmatch(name):
        return False
    try:
        target = (folder / name).resolve()
        root = folder.resolve()
        return target.parent == root and target.is_file()
    except OSError:
        return False


def read_file(vault: Path, name: str) -> tuple[bytes, str] | None:
    if not name or not FILE_NAME.fullmatch(name):
        return None
    folder = assets_dir(vault)
    try:
        root = folder.resolve()
        target = (folder / name).resolve()
        if target.parent != root or not target.is_file():
            return None
        if target.stat().st_size > MAX_FILE_BYTES:
            return None
        ctype = FILE_TYPES.get(target.suffix.lower())
        if not ctype:
            return None
        return target.read_bytes(), ctype
    except OSError:
        return None


def read_labs(path: Path, files_root: Path) -> tuple[list[dict], list[dict]]:
    try:
        f = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return [], []

    draws_map: dict[str, dict] = {}
    markers_map: dict[tuple[str, str], list[dict]] = defaultdict(list)

    with f:
        reader = csv.DictReader(f, strict=True)
        headers = reader.fieldnames or []
        if not REQUIRED_LAB_COLS.issubset(headers) or len(headers) != len(set(headers)):
            raise ValueError("invalid labs.csv header")
        for row in reader:
            if None in row or any(row[k] is None for k in REQUIRED_LAB_COLS):
                raise ValueError(f"invalid labs.csv row {reader.line_num}")
            day = (row["date"] or "").strip()
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError(f"invalid date at labs.csv row {reader.line_num}")
            panel = (row["panel"] or "").strip() or "other"
            marker = (row["marker"] or "").strip()
            val_str = (row["value"] or "").strip()
            if not marker or not val_str:
                raise ValueError(f"missing marker/value at labs.csv row {reader.line_num}")
            unit = (row.get("unit") or "").strip()
            ref_low = _opt_float(row.get("ref_low", ""))
            ref_high = _opt_float(row.get("ref_high", ""))
            num = _opt_float(val_str)
            flag = (row.get("flag") or "").strip().upper()
            if not flag and num is not None:
                if ref_high is not None and num > ref_high:
                    flag = "H"
                elif ref_low is not None and num < ref_low:
                    flag = "L"
            facility = (row.get("facility") or "").strip()
            pdf = (row.get("pdf") or "").strip() or None
            pdf_ok = _file_exists(files_root, pdf)
            note = (row.get("note") or "").strip()

            point = {
                "date": day,
                "value": val_str,
                "num": num,
                "unit": unit,
                "ref_low": ref_low,
                "ref_high": ref_high,
                "flag": flag,
                "facility": facility,
                "pdf": pdf if pdf_ok else None,
                "note": note,
            }
            markers_map[(panel, marker)].append(point)

            draw = draws_map.setdefault(day, {
                "date": day,
                "facility": facility,
                "pdf": pdf if pdf_ok else None,
                "count": 0,
                "flagged": 0,
                "panels": set(),
            })
            draw["count"] += 1
            if flag:
                draw["flagged"] += 1
            draw["panels"].add(panel)
            if not draw["facility"] and facility:
                draw["facility"] = facility
            if not draw["pdf"] and pdf_ok:
                draw["pdf"] = pdf

    draws = []
    for day in sorted(draws_map, reverse=True):
        d = draws_map[day]
        draws.append({
            "date": d["date"],
            "facility": d["facility"],
            "pdf": d["pdf"],
            "count": d["count"],
            "flagged": d["flagged"],
            "panels": sorted(d["panels"], key=lambda p: PANEL_ORDER.index(p) if p in PANEL_ORDER else 99),
        })

    by_panel: dict[str, list[dict]] = defaultdict(list)
    for (panel, marker), pts in markers_map.items():
        pts.sort(key=lambda p: p["date"])
        latest = pts[-1]
        num_pts = [p for p in pts if p["num"] is not None]
        prev = num_pts[-2] if len(num_pts) >= 2 else None
        delta = round(num_pts[-1]["num"] - prev["num"], 3) if (prev and latest["num"] is not None) else None
        by_panel[panel].append({
            "marker": marker,
            "panel": panel,
            "unit": latest["unit"] or next((p["unit"] for p in reversed(pts) if p["unit"]), ""),
            "numeric": len(num_pts) > 0,
            "latest": latest,
            "previous": prev,
            "delta": delta,
            "points": pts,
        })

    panels = []
    order = list(PANEL_ORDER) + [p for p in sorted(by_panel) if p not in PANEL_ORDER]
    for p in order:
        if p in by_panel:
            panels.append({"id": p, "markers": by_panel[p]})
    return draws, panels


def _infer_ref_flag(value_raw: str, ref_raw: str) -> str:
    """Fallback H/L flag when a numeric value falls outside a simple reference string."""
    val = _opt_float(str(value_raw).replace(",", "."))
    ref = (ref_raw or "").strip().replace(",", ".").replace("%", "").strip()
    if val is None or not ref:
        return ""
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*[–—-]\s*(-?\d+(?:\.\d+)?)", ref)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if val < lo:
            return "L"
        if val > hi:
            return "H"
        return ""
    m = re.fullmatch(r"(>=|≥|>)\s*(-?\d+(?:\.\d+)?)", ref)
    if m:
        op, lo = m.group(1), float(m.group(2))
        return "L" if (val <= lo if op == ">" else val < lo) else ""
    m = re.fullmatch(r"(<=|≤|<)\s*(-?\d+(?:\.\d+)?)", ref)
    if m:
        op, hi = m.group(1), float(m.group(2))
        return "H" if (val >= hi if op == "<" else val > hi) else ""
    return ""


def read_clinical(path: Path, files_root: Path) -> dict:
    empty = {
        "updated": "",
        "conditions": [],
        "spermiograms": [],
        "imaging": [],
        "vaccines": [],
        "watch_items": [],
        "cycle_lab_checklist": [],
    }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    if not isinstance(raw, dict):
        raise ValueError("invalid clinical.json")

    imaging = []
    for item in raw.get("imaging") or []:
        pdf = item.get("pdf")
        imaging.append({
            **item,
            "pdf": pdf if _file_exists(files_root, pdf) else None,
        })

    spermiograms = []
    for sperm in raw.get("spermiograms") or []:
        metrics = []
        for metric in sperm.get("metrics") or []:
            flag = str(metric.get("flag") or "").strip().upper()
            if not flag:
                flag = _infer_ref_flag(metric.get("value", ""), metric.get("ref", ""))
            metrics.append({**metric, "flag": flag})
        spermiograms.append({**sperm, "metrics": metrics})

    return {
        "updated": raw.get("updated", ""),
        "conditions": raw.get("conditions") or [],
        "spermiograms": spermiograms,
        "imaging": imaging,
        "vaccines": raw.get("vaccines") or [],
        "watch_items": raw.get("watch_items") or [],
        "cycle_lab_checklist": raw.get("cycle_lab_checklist") or [],
    }


def read(vault: Path) -> dict:
    files_root = assets_dir(vault)
    draws, panels = read_labs(vault / LABS_CSV, files_root)
    clinical = read_clinical(vault / CLINICAL_JSON, files_root)
    flagged_latest = []
    for panel in panels:
        for m in panel["markers"]:
            if m["latest"]["flag"]:
                flagged_latest.append({
                    "panel": panel["id"],
                    "marker": m["marker"],
                    "unit": m["unit"],
                    **m["latest"],
                })
    return {
        "draws": draws,
        "panels": panels,
        "flagged_latest": flagged_latest,
        **clinical,
    }
