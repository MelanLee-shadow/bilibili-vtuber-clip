"""Task D regression: real Pillow pixels, deterministic fake CPA, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.autoslice.cover_punch_semantics import _validated_punch_lines
from src.autoslice.title_cover_candidates import choose_rows, score_candidate, sha
from src.autoslice.cover_private_font import FILE_NAME, resolve_private_cover_font

SRT = "1\n00:00:01,000 --> 00:00:03,000\n小李说什么，不许讨厌我\n\n2\n00:00:04,000 --> 00:00:06,000\n我讨厌你，你不许讨厌我\n"
LINES = ["小李：什么", "不许讨厌我"]


def verdict(*, present=None, hook=2, face=None):
    return {
        "people": {
            "expected": ["李豆沙", "kmx"],
            "present": present or ["李豆沙", "kmx"],
            "reason": "OFFLINE fixture: all specified participants are drawn",
        },
        "hook_fit": {"score": hook, "reason": "OFFLINE fixture: visible sourced reaction"},
        **{
            key: {"pass": True, "reason": "OFFLINE fixture: comparison against synthetic source"}
            for key in ("clean_layers", "identity", "source_faithful", "no_fabrication")
        },
        "face": face or [1300, 300, 1700, 850],
        "keep": [],
    }


def row(identifier="a", route="screenshot", size=200, **kwargs):
    return {
        "id": identifier,
        "route": route,
        "status": "RENDERED",
        "punch_font_size": size,
        "verdict": verdict(**kwargs),
    }


def test_skill_formula_saturation_and_realism_tie():
    recent = {"previous_route": "ai_scene"}
    a = score_candidate(row(size=200), participants=["李豆沙", "kmx"], recent=recent, host="李豆沙")
    b = score_candidate(row(size=600), participants=["李豆沙", "kmx"], recent=recent, host="李豆沙")
    assert a == b and a["total"] == 15
    rendered, selected = choose_rows(
        [row("ai", "ai_sticker", size=200), row("real", "screenshot", size=150)],
        participants=["李豆沙", "kmx"],
        recent=recent,
    )
    assert rendered[0]["score"]["total"] == rendered[1]["score"]["total"]
    assert selected == "real"


@pytest.mark.parametrize(
    "field", ["people", "hook_fit", "clean_layers", "identity", "source_faithful", "no_fabrication"]
)
def test_every_cpa_axis_needs_a_reason(field):
    candidate = row()
    candidate["verdict"][field]["reason"] = ""
    assert score_candidate(candidate, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")["status"] == "VETO"


def test_the_host_is_the_channels_host_not_a_fixed_name():
    """Goldfish report 7 (#52): on another channel the judge saw the host and the cover was vetoed HOST_MISSING."""
    candidate = row(present=["礼墨"])
    candidate["verdict"]["people"]["expected"] = ["礼墨"]
    seen = score_candidate(candidate, participants=["礼墨"], recent={}, host="礼墨")
    assert "HOST_MISSING" not in seen["vetoes"] and seen["P"] == 2
    assert "HOST_MISSING" in score_candidate(candidate, participants=["礼墨"], recent={}, host="李豆沙")["vetoes"]


def test_missing_people_and_repeated_emote_are_not_boolean_shortcuts():
    candidate = row(present=["李豆沙"])
    result = score_candidate(candidate, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")
    assert result["P"] == 1
    candidate["main_emote"] = "emote:08"
    assert (
        "MAIN_EMOTE_REPEATED"
        in score_candidate(
            candidate,
            participants=["李豆沙", "kmx"],
            recent={"source_session_main_emotes": ["emote:08"]},
            host="李豆沙",
        )["advice"]
    )
    candidate["verdict"]["people"]["expected"] = ["李豆沙"]
    assert (
        "STORY_PARTICIPANTS_DISAGREE"
        in score_candidate(candidate, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")["vetoes"]
    )


def test_small_observed_face_is_advice_but_out_of_bounds_is_refused():
    small = score_candidate(row(face=[1300, 300, 1700, 569]), participants=["李豆沙", "kmx"], recent={}, host="李豆沙")
    assert small["status"] == "ELIGIBLE" and "MAIN_FACE_BELOW_25_PERCENT" in small["advice"]
    invalid = score_candidate(row(face=[1300, 300, 2000, 900]), participants=["李豆沙", "kmx"], recent={}, host="李豆沙")
    assert invalid["status"] == "VETO" and "CPA_FACE_BOX_INVALID" in invalid["vetoes"]


def test_final_image_face_cannot_hide_behind_false_layout_box():
    candidate = row()
    candidate["render"] = {"measured_lines": [{"x": 1300, "y": 320, "w": 250, "h": 200}]}
    assert (
        "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY"
        in score_candidate(candidate, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")["vetoes"]
    )


def test_a_line_that_only_grazes_a_judged_face_box_does_not_cover_the_face():
    """2010-05-27 replay (main, 11 collaboration clips): all 8 candidates vetoed for overlap were the judge's guest-face box reaching
    into the hair above the face the split screen placed; 1696920's line 1 ended at y=196 and the judge's box began at
    177 (the face at 209).  The skill: 头发和熊猫耳可以被字压住，脸不行."""
    graze = row()
    graze["verdict"]["keep"] = [[761, 177, 1197, 568]]
    graze["render"] = {"measured_lines": [{"x": 260, "y": 30, "w": 682, "h": 166}]}
    assert "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY" not in score_candidate(
        graze, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")["vetoes"]
    over_eyes = row()
    over_eyes["verdict"]["keep"] = [[761, 177, 1197, 568]]
    over_eyes["render"] = {"measured_lines": [{"x": 700, "y": 150, "w": 600, "h": 160}]}
    assert "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY" in score_candidate(
        over_eyes, participants=["李豆沙", "kmx"], recent={}, host="李豆沙")["vetoes"]


@pytest.mark.parametrize(
    "line,valid",
    [
        ("小李：什么", True),
        ("好", True),
        ("一二三四五六七八九", True),
        ("一二三四五六七八九十", False),
        ("你好，朋友", False),
    ],
)
def test_colon_and_nine_character_shape(line, valid):
    assert bool(_validated_punch_lines({"main": line}, "")) is valid


def test_private_font_cannot_be_claimed_by_package_or_wrong_hash(tmp_path, monkeypatch):
    private = tmp_path.resolve() / "private"
    private.mkdir()
    font = private / FILE_NAME
    font.write_bytes(b"OFFLINE TEST FONT FORMAT STUB -- not a font")
    manifest = private / "cover-font.json"
    binding = {
        "schema_version": "lidousha-private-cover-font.v1",
        "acquisition": "OFFICIAL_DOWNLOAD",
        "font_file_name": FILE_NAME,
        "source_page": "https://www.reeji.com/fixture",
        "download_url": "https://www.reeji.com/fixture.ttf",
        "font_family": "REEJI-ZhenyanGB",
        "font_style": "Regular",
        "font_sha256": "sha256:" + "0" * 64,
    }
    manifest.write_text(json.dumps(binding))
    # The required pytest basetemp is inside this worktree: verify that guard,
    # then isolate the hash/source/format checks that require a private path.
    from src.autoslice import cover_private_font
    if not cover_private_font._outside_repository(manifest):
        with pytest.raises(ValueError, match="MUST_STAY_OUTSIDE_REPOSITORY"):
            resolve_private_cover_font(binding_path=manifest)
    monkeypatch.setattr(cover_private_font, "_outside_repository", lambda _path: True)
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        resolve_private_cover_font(binding_path=manifest)
    binding["font_sha256"] = sha(font)
    binding["download_url"] = "https://mirror.invalid/a.ttf"
    manifest.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="SOURCE_INVALID"):
        resolve_private_cover_font(binding_path=manifest)
    binding["download_url"] = "https://www.reeji.com/fixture.ttf"
    manifest.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="FORMAT_INVALID"):
        resolve_private_cover_font(binding_path=manifest)
    monkeypatch.setenv("LIDOUSHA_COVER_FONT_BINDING", str(private / "missing.json"))
    with pytest.raises(ValueError, match="BINDING_MISSING"):
        resolve_private_cover_font()


def test_private_title_cover_assets_have_one_root_and_tests_never_read_production(monkeypatch):
    """The font binding and the shabutton catalog sit under one root (title_cover_private); the suite points it at a
    directory that does not exist, so no test stats /opt/bilive/private (root-only on the host: PermissionError for
    the CI user, 2010-05-21).  No other module may spell that path."""
    from src.autoslice import cover_private_font, title_cover_private, title_cover_shabutton

    production = title_cover_private.DEFAULT_ROOT
    for path in (title_cover_shabutton.manifest_path(), cover_private_font.default_binding()):
        assert production not in path.parents and not path.exists()
    monkeypatch.delenv(title_cover_private.ROOT_ENV)
    assert title_cover_shabutton.manifest_path() == production / "shabutton/source-manifest.json"
    assert cover_private_font.default_binding() == production / "fonts/cover-font.json"
    source = Path(__file__).resolve().parents[1] / "src"
    spelled = sorted(str(p.relative_to(source)) for p in source.rglob("*.py") if "/opt/bilive/private" in p.read_text(encoding="utf-8"))
    assert spelled == ["autoslice/title_cover_private.py"]
