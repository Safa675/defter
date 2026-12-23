import csv
import json
from pathlib import Path

import pytest

from defter.site import health, protocol


def test_health_reads_labs_clinical_and_rejects_traversal(tmp_path, monkeypatch):
    vault = tmp_path / "repo"
    assets = tmp_path / "assets"
    (vault / "notes/personal/health").mkdir(parents=True)
    (assets / "health").mkdir(parents=True)
    monkeypatch.setenv("BRAIN_ASSETS", str(assets))

    (assets / "health/lab-2026.pdf").write_bytes(b"%PDF-1.4\nfake")
    (assets / "secret.pdf").write_bytes(b"secret")

    with (vault / "notes/personal/health/labs.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "panel", "marker", "value", "unit", "ref_low", "ref_high", "flag", "facility", "pdf", "note"])
        w.writerow(["2026-02-11", "cbc_iron", "Ferritin", "72.22", "µg/L", "30", "400", "", "Rize AHB", "lab-2026.pdf", ""])
        w.writerow(["2026-10-14", "cbc_iron", "Ferritin", "37.6", "µg/L", "24", "330", "", "Narlıdere", "lab-2026.pdf", "down"])
        w.writerow(["2026-10-14", "metabolic_kidney", "Uric Acid", "8.33", "mg/dL", "3.5", "7.2", "H", "Narlıdere", "lab-2026.pdf", ""])
        w.writerow(["2026-10-14", "micronutrients", "Magnesium", "1.75", "mg/dL", "1.8", "2.6", "", "Narlıdere", "lab-2026.pdf", "unflagged low"])

    clinical = {
        "updated": "2026-12-23",
        "conditions": [{"id": "varicocele", "name_en": "Left Varicocele", "status": "active"}],
        "spermiograms": [{
            "date": "2026-11-25",
            "metrics": [
                {"name_en": "Volume", "value": "6.5", "ref": "> 1.4", "flag": ""},
                {"name_en": "Vitality", "value": "44.2", "ref": "≥ 54%", "flag": ""},
                {"name_en": "pH", "value": "7.0", "ref": "7.2–8.0", "flag": ""},
            ],
        }],
        "imaging": [{"date": "2025-06-13", "title_en": "PA Chest", "pdf": "lab-2026.pdf"}],
        "vaccines": [],
        "watch_items": [],
        "cycle_lab_checklist": [],
    }
    (vault / "notes/personal/health/clinical.json").write_text(json.dumps(clinical), encoding="utf-8")

    data = health.read(vault)
    assert len(data["conditions"]) == 1
    assert data["conditions"][0]["id"] == "varicocele"
    assert len(data["draws"]) == 2
    assert data["draws"][0]["date"] == "2026-10-14"
    assert data["draws"][0]["flagged"] == 2
    assert data["draws"][0]["pdf"] == "lab-2026.pdf"

    panels = {p["id"]: p["markers"] for p in data["panels"]}
    ferritin = panels["cbc_iron"][0]
    assert ferritin["delta"] == pytest.approx(-34.62)
    assert len(ferritin["points"]) == 2
    assert len(data["flagged_latest"]) == 2
    assert {x["marker"]: x["flag"] for x in data["flagged_latest"]} == {"Uric Acid": "H", "Magnesium": "L"}
    sperm_flags = {m["name_en"]: m["flag"] for m in data["spermiograms"][0]["metrics"]}
    assert sperm_flags == {"Volume": "", "Vitality": "L", "pH": "L"}
    assert data["imaging"][0]["pdf"] == "lab-2026.pdf"

    # Safe file read & path traversal rejection
    assert health.read_file(vault, "lab-2026.pdf")[1] == "application/pdf"
    assert health.read_file(vault, "../secret.pdf") is None
    assert health.read_file(vault, "missing.pdf") is None


def test_protocol_read_and_missing_fallback(tmp_path):
    assert protocol.read(tmp_path)["daily_active"] == []

    folder = tmp_path / "notes/personal/fitness"
    folder.mkdir(parents=True)
    payload = {
        "updated": "2026-12-19",
        "phase": {"status": "pre_cycle_cut", "title_en": "Cut"},
        "daily_active": [{"name": "Creatine", "dose": "5 g"}],
        "cycle_compounds": [],
        "inventory": [{"item": "Tamoxifen", "status": "on_hand"}],
        "reactive_ancillaries": [],
        "hard_exclusions": [],
    }
    (folder / "protocol.json").write_text(json.dumps(payload), encoding="utf-8")
    out = protocol.read(tmp_path)
    assert out["daily_active"][0]["name"] == "Creatine"
    assert out["inventory"][0]["status"] == "on_hand"


def test_real_vault_health_and_protocol_smoke():
    real_vault = Path.home() / "brain/repo"
    if not (real_vault / "notes/personal/health/labs.csv").exists():
        pytest.skip("vault not present")
    h = health.read(real_vault)
    assert len(h["draws"]) == 22
    assert len(h["conditions"]) >= 6
    assert len(h["spermiograms"]) == 1
    assert len(h["imaging"]) >= 9
    assert sum(1 for d in h["draws"] if d["pdf"]) == 22
    assert sum(1 for img in h["imaging"] if img["pdf"]) == 3
    p = protocol.read(real_vault)
    assert len(p["daily_active"]) >= 5
    assert len(p["inventory"]) >= 5
