"""Browser-captured links are part of the local Defter timeline."""
import json
import sys
from pathlib import Path

import pytest

from defter.changes import delta
from defter.store import refresh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "third_party" / "cfv" / "src" / "site"))
from cfv_site.data import Store
from cfv_site.decisions import Decisions


def test_google_photos_capture_refreshes_timeline_without_duplicates(tmp_path):
    db_path = tmp_path / "cfv.sqlite"
    vault = tmp_path / "vault"
    life = tmp_path / "life"
    photos = life / "photos"
    photos.mkdir(parents=True)
    day = "2026-12-10"
    photo_url = "https://photos.google.com/u/1/photo/ExamplePhoto"
    video_url = "https://photos.google.com/photo/ExampleVideo"
    for number, url, kind, date in (
        (1, photo_url, "photo", "2026-12-09"),
        (2, video_url, "video", day),
        (3, photo_url, "photo", day),
    ):
        (photos / f"google-photos-{number}.json").write_text(json.dumps({"url": url, "kind": kind, "day": date}))

    refresh(db_path, vault, life=life)
    refresh(db_path, vault, life=life)
    decisions = Decisions(tmp_path / "decisions.sqlite")
    store = Store(db_path, decisions, life_dir=life)
    records = store.photos("2026-12-09", day)
    assert len(records) == 2
    assert {(r["d"], r["kind"], r["google_url"]) for r in records} == {
        (day, "photo", photo_url), (day, "video", video_url),
    }
    group, = [node for node in store.window("2026-12-09", day)["nodes"] if node["type"] == "photos"]
    assert group["n"] == 2 and group["tmid"] == day and group["media"] is None
    assert delta(db_path, since="2026-12-01", kinds=["photo", "video"])["changes"] == []

    (photos / "google-photos-4.json").write_text(json.dumps({
        "url": "https://photos.google.com.example.invalid/photo/ExamplePhoto", "kind": "photo", "day": day,
    }))
    with pytest.raises(ValueError, match="Invalid URL"):
        refresh(db_path, vault, life=life)
    assert Store(db_path, decisions).photos(day, day) == records
