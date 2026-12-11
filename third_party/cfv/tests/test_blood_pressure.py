import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/site"))
from cfv_site import blood_pressure as bp  # noqa: E402

HEADER = "date,time,systolic,diastolic,pulse,arm,posture,note,source\n"


def test_missing_ledger(tmp_path):
    assert bp.read(tmp_path) == {
        "readings": [], "days": [], "reference_band": None,
        "rolling": {"7d": bp.averages([]), "30d": bp.averages([])},
    }


def test_readings_and_calendar_averages(tmp_path):
    ledger = tmp_path / bp.LEDGER
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        HEADER
        + "2026-12-11,20:00,124,75,68,right,seated,,\n"
          "2026-12-11,08:15,130,79,,left,seated,\"second, relaxed\",entry-a\n"
          "2026-12-11,08:00,140,90,76,left,seated,first,\n"
          "2026-12-11,,110,70,,,,untimed,\n"
          "2026-12-05,10:00,120,70,60,,,,\n"
          "2026-12-04,09:00,120,70,,,,,\n"
          "2026-11-12,09:00,125,75,60,,,,\n"
          "2026-11-11,09:00,180,120,90,,,,\n",
        encoding="utf-8-sig",
    )
    result = bp.summarize(bp.read_rows(ledger), today=date(2026, 12, 11))
    assert result["readings"][-2] == {
        "date": "2026-12-11", "time": "08:15", "systolic": 130, "diastolic": 79, "pulse": None,
        "arm": "left", "posture": "seated", "note": "second, relaxed", "source": "entry-a",
    }
    day = result["days"][-1]
    assert {k: day[k] for k in ("count", "systolic", "diastolic", "pulse")} == {
        "count": 4, "systolic": 126, "diastolic": 78.5, "pulse": 72,
    }
    sessions = day["sessions"]
    assert [s["count"] for s in sessions] == [1, 2, 1]
    assert [s["first_reading"] for s in sessions] == [4, 5, 7]
    assert sessions[0]["start_time"] is None
    assert sessions[1] == {
        "first_reading": 5, "start_time": "08:00", "end_time": "08:15",
        "count": 2, "systolic": 135, "diastolic": 84.5, "pulse": 76,
    }
    assert result["rolling"] == {
        "7d": {"count": 5, "systolic": 124.8, "diastolic": 76.8, "pulse": 68},
        "30d": {"count": 7, "systolic": 124.1, "diastolic": 75.6, "pulse": 66},
    }
    assert result["reference_band"] == "elevated"
    tomorrow = {"date": "2026-12-12", "time": None, "systolic": 150, "diastolic": 90, "pulse": None}
    assert bp.summarize([*result["readings"], tomorrow], today=date(2026, 12, 11))["rolling"] == result["rolling"]


def test_minimal_header_and_repeated_time(tmp_path):
    ledger = tmp_path / "bp.csv"
    ledger.write_text("date,systolic,diastolic,time\n2026-12-11,128,78,08:00\n2026-12-11,124,76,08:00\n")
    readings = bp.read_rows(ledger)
    assert len(readings) == 2
    assert readings[0]["pulse"] is None
    sessions = bp.summarize(readings)["days"][0]["sessions"]
    assert len(sessions) == 1 and sessions[0]["count"] == 2 and sessions[0]["pulse"] is None


@pytest.mark.parametrize("row", [
    "2026-02-29,08:00,120,80,70", "20261211,08:00,120,80,70",
    "2026-12-11,8:00,120,80,70", "2026-12-11,24:00,120,80,70", "2026-12-11,08:60,120,80,70",
    "2026-12-11,,0,80,70", "2026-12-11,,301,80,70", "2026-12-11,,120,80.5,70",
    "2026-12-11,,80,80,70", "2026-12-11,,120,80,-70", "2026-12-11,,120,80,301",
    "2026-12-11,,120", "2026-12-11,,120,80,70,unexpected",
])
def test_rejects_invalid_reading(tmp_path, row):
    ledger = tmp_path / "bp.csv"
    ledger.write_text("date,time,systolic,diastolic,pulse\n" + row + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="row 2"):
        bp.read_rows(ledger)


@pytest.mark.parametrize(("sys", "dia", "expected"), [
    (119, 79, "normal"), (120, 79, "elevated"), (129, 79, "elevated"),
    (130, 79, "stage_1"), (118, 80, "stage_1"), (140, 79, "stage_2"), (125, 90, "stage_2"),
])
def test_reference_band(sys, dia, expected):
    assert bp.band(sys, dia) == expected
