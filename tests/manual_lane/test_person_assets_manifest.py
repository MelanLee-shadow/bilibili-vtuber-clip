"""The committed person asset pack manifest (assets/manual_lane/person_assets.v1.json; 70-cover-layout 「联动嘉宾」): every
picture names its source, and the pictures the cover may use have their face on their figure.  Private: the manifest is
stripped from the public snapshot (scripts/export_oss_snapshot.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from src.autoslice.manual_lane import cover_guests

REPO = Path(__file__).resolve().parents[2]
SUMI, AWA = "礼墨Sumi", "安晚awa"


def test_every_cover_picture_of_the_manifest_has_its_face_on_its_figure_and_its_source():
    manifest = cover_guests.load_manifest()
    usable = {}
    for person in manifest["people"]:
        layer = cover_guests.cover_layer(person, "/pack")
        if isinstance(layer, dict):
            usable[person["name"]] = layer
            fig, face = layer["fig"], layer["face"]
            assert fig[0] <= face[0] < face[2] <= fig[2] and fig[1] <= face[1] < face[3] <= fig[3]
        for asset in person["assets"]:
            assert asset["source_url"].startswith("https://") and len(asset["sha256"]) == 64 and asset["fetched_at"]
            assert not Path(asset["file"]).is_absolute() and asset["file"].startswith(f"{person['bilibili_mid']}/")
    assert {SUMI, AWA, "南町Nightin"} <= set(usable)            # the three colleagues of the autumn's collaborations


def test_the_manifest_is_written_as_the_fetch_script_writes_it():
    spec = importlib.util.spec_from_file_location("manifest_fetch", REPO / "scripts/fetch_person_assets.py")
    fetch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fetch)
    text = cover_guests.MANIFEST.read_text(encoding="utf-8")
    assert fetch.dumps(json.loads(text)) == text            # a refresh shows only the lines that changed
