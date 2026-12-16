import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/site"))
from cfv_site import progress  # noqa: E402

CHECKIN_HEADER = "date,photo,comparable,arm_cm,chest_cm,thigh_cm,shoulders_cm,note\n"
LIFT_HEADER = "date,lift,weight_kg,reps,note\n"
ESTIMATE_HEADER = "from,to,change_kg,low_kg,high_kg,method,basis,note\n"
BODY_HEADER = "date,weight_kg,waist_navel_cm,waist_natural_cm,source,note\n"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.delenv("BRAIN_ASSETS", raising=False)
    root = tmp_path / "repo"
    (root / progress.FOLDER).mkdir(parents=True)
    return root


def write(vault, ledger, text):
    (vault / ledger).write_text(text, encoding="utf-8-sig")


def test_missing_ledgers(vault):
    assert progress.read(vault) == {"checkins": [], "lifts": [], "sets": [], "estimates": []}


def test_checkins_attach_nearest_body_entry_and_photo_state(vault):
    photos = progress.photo_dir(vault)
    photos.mkdir(parents=True)
    (photos / "a.jpg").write_bytes(b"jpeg")
    write(vault, progress.FOLDER / "body.csv",
          BODY_HEADER + "2026-12-01,95,92,,,\n2026-12-04,94,91.5,,,\n2026-12-20,90,88,,,\n")
    write(vault, progress.CHECKINS,
          CHECKIN_HEADER
          + "2026-12-10,a.jpg,yes,38,,,,\n"
            "2026-12-02,gone.jpg,no,,,,,bad light\n"
            "2026-11-01,,,,,,,\n")
    result = progress.read(vault)["checkins"]
    assert [row["date"] for row in result] == ["2026-11-01", "2026-12-02", "2026-12-10"]
    assert result[0]["weight_kg"] is None and result[0]["body_date"] is None
    assert result[1]["weight_kg"] == 95 and result[1]["comparable"] is False
    assert result[1]["photo"] == "gone.jpg" and result[1]["photo_available"] is False
    # 2026-12-10 is 6 days from the 12-04 entry and 10 from 12-20, so the nearer one within a week wins.
    assert result[2]["weight_kg"] == 94 and result[2]["body_date"] == "2026-12-04"
    assert result[2]["photo_available"] is True and result[2]["comparable"] is True
    assert result[2]["arm_cm"] == 38 and result[2]["chest_cm"] is None


@pytest.mark.parametrize("row", [
    "2026-12-10,../secret.jpg,,,,,,",
    "2026-12-10,sub/a.jpg,,,,,,",
    "2026-12-10,a.gif,,,,,,",
    "2026-12-10,,maybe,,,,,",
    "2026-12-10,,,4,,,,",
    "2026-12-10,,,abc,,,,",
    "2026-13-10,,,,,,,",
])
def test_bad_checkin_rows_are_rejected(vault, row):
    write(vault, progress.CHECKINS, CHECKIN_HEADER + row + "\n")
    with pytest.raises(ValueError):
        progress.read(vault)


def test_duplicate_checkin_dates_are_rejected(vault):
    write(vault, progress.CHECKINS, CHECKIN_HEADER + "2026-12-10,,,,,,,\n2026-12-10,,,,,,,\n")
    with pytest.raises(ValueError, match="duplicate"):
        progress.read(vault)


def test_lifts_use_the_best_epley_set_of_each_day(vault):
    write(vault, progress.LIFTS,
          LIFT_HEADER
          + "2026-10-15,Bench,102,1,\n"
            "2026-11-15,Bench,80,8,\n"
            "2026-11-15,Bench,90,3,\n"
            "2026-12-01,Bench,60,20,too long to trend\n"
            "2026-10-15,Squat,135,1,\n")
    result = progress.read(vault)
    assert progress.e1rm(100, 1) == 100 and progress.e1rm(100, 5) == 116.7 and progress.e1rm(100, 13) is None
    bench = next(row for row in result["lifts"] if row["lift"] == "Bench")
    assert bench["points"] == [{"date": "2026-10-15", "e1rm_kg": 102}, {"date": "2026-11-15", "e1rm_kg": 101.3}]
    assert bench["first"]["e1rm_kg"] == 102 and bench["latest"]["date"] == "2026-11-15"
    assert bench["best"]["e1rm_kg"] == 102 and bench["change_kg"] == -0.7
    assert len(result["sets"]) == 5
    assert next(row for row in result["sets"] if row["reps"] == 20)["e1rm_kg"] is None


@pytest.mark.parametrize("row", [
    "2026-10-15,,100,1,", "2026-10-15,Bench,0,1,", "2026-10-15,Bench,100,0,",
    "2026-10-15,Bench,100,2.5,", "2026-10-15,Bench,nan,1,", "2026-10-15,Bench,1000,1,",
])
def test_bad_lift_rows_are_rejected(vault, row):
    write(vault, progress.LIFTS, LIFT_HEADER + row + "\n")
    with pytest.raises(ValueError):
        progress.read(vault)


def test_estimates_keep_their_range_and_flag_unresolved_ones(vault):
    write(vault, progress.ESTIMATES,
          ESTIMATE_HEADER
          + "2026-09-01,2026-12-01,1,-2,4,photo,two photos,\n"
            "2024-11-01,2026-11-01,3,2,5,photo,\"four photos, one dropped\",estimate\n")
    result = progress.read(vault)["estimates"]
    assert [row["to"] for row in result] == ["2026-11-01", "2026-12-01"]
    assert result[0]["resolved"] is True and result[0]["basis"] == "four photos, one dropped"
    assert result[1]["resolved"] is False and result[1]["change_kg"] == 1


@pytest.mark.parametrize("row", [
    "2026-09-01,2026-12-01,5,-2,4,photo,,",
    "2026-12-01,2026-09-01,1,0,2,photo,,",
    "2026-09-01,2026-12-01,1,0,2,,,",
    "2026-09-01,2026-12-01,1,0,200,photo,,",
])
def test_bad_estimates_are_rejected(vault, row):
    write(vault, progress.ESTIMATES, ESTIMATE_HEADER + row + "\n")
    with pytest.raises(ValueError):
        progress.read(vault)


def test_there_is_no_scan_ledger():
    assert not [name for name in vars(progress) if "dexa" in name.lower() or "scan" in name.lower()]


def test_photo_reads_stay_inside_the_photo_folder(vault, tmp_path):
    folder = progress.photo_dir(vault)
    folder.mkdir(parents=True)
    (folder / "front.JPG").write_bytes(b"front")
    (tmp_path / "assets" / "outside.jpg").write_bytes(b"outside")
    (folder / "huge.png").write_bytes(b"x" * (progress.MAX_PHOTO_BYTES + 1))
    (folder / "link.jpg").symlink_to(tmp_path / "assets" / "outside.jpg")
    assert progress.read_photo(vault, "front.JPG") == (b"front", "image/jpeg")
    for name in ("../outside.jpg", "..%2Foutside.jpg", "sub/front.jpg", "missing.jpg", "front.txt",
                 "huge.png", "link.jpg", ""):
        assert progress.read_photo(vault, name) is None


def test_brain_assets_overrides_the_default_photo_folder(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ASSETS", str(tmp_path / "elsewhere"))
    assert progress.photo_dir(vault) == tmp_path / "elsewhere" / progress.PHOTO_FOLDER
