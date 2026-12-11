import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/site"))
from cfv_site import macros  # noqa: E402


def test_ledger_handles_backfill_unknown_values_and_reopened_days(tmp_path):
    root = tmp_path / "notes/personal/fitness"
    root.mkdir(parents=True)
    targets = dict(kcal_min=1900, kcal_max=2300, maintenance_kcal=3000, protein_min_g=160, protein_max_g=200)
    (root / "macros-targets.json").write_text(json.dumps(targets))
    ledger = root / "macros.csv"
    with ledger.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "meal", "items", *macros.NUTRIENTS, "status", "source", "note"])
        writer.writerows([
            ["2026-11-13", "day", "", 2460, 176, "", "", "open", "", "K ve Y eksik"],
            ["2026-11-14", 2, "Yoğurt, yulaf", 370, 23.5, 50, 8, "eaten", "", "Tahmin"],
            ["2026-11-14", 1, "Whey", 110, 25, 1, 0.5, "closed", "", ""],
            ["2026-11-14", 3, "Pilav", 400, 6, 60, 4, "planned", "", ""],
        ])
    result = macros.read(tmp_path, now=datetime(2026, 11, 14, 20, 59, 59, tzinfo=timezone.utc))
    assert result["targets"] == targets
    backfill, meals = result["days"]
    assert backfill["meals"] == [] and backfill["carbs_g"] is None and backfill["note"] == "K ve Y eksik"
    assert (meals["kcal"], meals["protein_g"], meals["fat_g"], meals["closed"]) == (480, 48.5, 8.5, False)
    assert [m["items"] for m in meals["meals"]] == ["Whey", "Yoğurt, yulaf"]
    assert backfill["closed"] and result["next_midnight"] == "2026-11-15T00:00:00+03:00"
    with (root / "macros-history-meals.csv").open("w") as f:
        f.write("date,meal,items,kcal,protein_g,carbs_g,fat_g,status,source,note\n"
                "2026-11-13,1,Tavuk,875,72,87,26,eaten,,\n")
    at_midnight = macros.read(tmp_path, now=datetime(2026, 11, 14, 21, 0, tzinfo=timezone.utc))
    past, just_closed = at_midnight["days"]
    assert just_closed["closed"] and past["kcal"] == 2460 and past["meals"][0]["kcal"] == 875
    with ledger.open("a") as f:
        f.write("2026-11-14,day,,480,48.5,51,8.5,closed,,\n")
    with pytest.raises(ValueError, match="overlapping"):
        macros.read(tmp_path)


def test_body_measurements_sparse_targets_and_validation(tmp_path):
    root = tmp_path / "notes/personal/fitness"
    root.mkdir(parents=True)
    targets = dict(
        kcal_min=2000, kcal_max=2200, maintenance_kcal=3100,
        protein_min_g=180, protein_max_g=200, weight_target_kg=90,
    )
    (root / "macros-targets.json").write_text(json.dumps(targets))
    (root / "macros.csv").write_text(
        "date,meal,items,kcal,protein_g,carbs_g,fat_g,status,source,note\n"
        "2026-12-05,1,Whey,110,25,1,0.5,closed,abc123,\n",
        encoding="utf-8",
    )
    body_csv = root / "body.csv"
    body_csv.write_text(
        "date,weight_kg,waist_navel_cm,waist_natural_cm,source,note\n"
        "2026-12-05,,85,81,def456,akşam mezura\n"
        "2026-11-07,96.5,,,abc111,başlangıç\n"
        "2026-11-21,,87,,bcd222,göbek baz\n",
        encoding="utf-8",
    )
    res = macros.read(tmp_path, now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc))
    assert res["targets"]["weight_target_kg"] == 90
    assert [r["date"] for r in res["body"]] == ["2026-11-07", "2026-11-21", "2026-12-05"]
    assert res["body"][0]["weight_kg"] == 96.5 and res["body"][0]["waist_navel_cm"] is None
    assert res["body"][2]["waist_navel_cm"] == 85 and res["body"][2]["waist_natural_cm"] == 81

    # Duplicate date rejected
    with body_csv.open("a", encoding="utf-8") as f:
        f.write("2026-11-07,95,,,dup,duplicate\n")
    with pytest.raises(ValueError, match="duplicate"):
        macros.read(tmp_path)


def test_fitness_has_local_today_and_targets_before_first_meal(tmp_path):
    root = tmp_path / "notes/personal/fitness"
    root.mkdir(parents=True)
    targets = dict(kcal_min=1900, kcal_max=2100, maintenance_kcal=2700,
                   protein_min_g=155, protein_max_g=180)
    (root / "macros-targets.json").write_text(json.dumps({**targets, "phase": "  Örnek dönem  "}))
    (root / "body.csv").write_text(
        "date,weight_kg,waist_navel_cm,waist_natural_cm,source,note\n2026-12-10,89,,,,\n"
    )
    result = macros.read(tmp_path, now=datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc))
    assert result["today"] == "2026-12-11" and result["phase"] == "Örnek dönem"
    assert result["days"] == [] and result["targets"] == targets
    assert result["body"][0]["weight_kg"] == 89
