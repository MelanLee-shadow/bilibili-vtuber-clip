"""The burned host/guest subtitle styles are the channel's own (profile asset subtitle_burn_style).

Owner a clip of another channel must not carry this channel's host subtitles."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

import scripts.apply_speaker_turn_overrides as overrides
from src.autoslice.channel_profile import ChannelProfileError
from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt

ROOT = Path(__file__).resolve().parents[1]
# The approved Resource Han Rounded CN Heavy 84pt styles , byte for byte.
LIDOUSHA_HOST = ("Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,"
                 "0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1")
LIDOUSHA_GUEST = ("Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,"
                  "0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1")
SRT = "1\n00:00:01,000 --> 00:00:02,000\n你好\n"


def test_the_default_channel_keeps_its_approved_styles_byte_for_byte():
    assert overrides.CHANNEL_PROFILE.profile_id == "lidousha"
    assert overrides.channel_burn_styles() == {"host": LIDOUSHA_HOST, "guest": LIDOUSHA_GUEST}
    assert overrides.LDS_SAPPHIRE_STYLE == LIDOUSHA_HOST and overrides.GUEST_WHITE_STYLE == LIDOUSHA_GUEST


def _profile_with(tmp_path: Path, document: object | None):
    files = dict(overrides.CHANNEL_PROFILE.asset_files)
    if document is None:
        files.pop("subtitle_burn_style")
    else:
        path = tmp_path / "subtitle_burn_style.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        files["subtitle_burn_style"] = path
    return dataclasses.replace(overrides.CHANNEL_PROFILE, asset_files=files)


def test_another_channel_burns_its_own_host_colour(tmp_path, monkeypatch):
    gold = LIDOUSHA_HOST.replace("&H00BA520F", "&H001A90C8")
    profile = _profile_with(tmp_path, {"schema_version": "channel-subtitle-burn-style.v1",
                                       "host": gold, "guest": LIDOUSHA_GUEST})
    monkeypatch.setattr(overrides, "CHANNEL_PROFILE", profile)
    srt, ass = tmp_path / "a.srt", tmp_path / "a.ass"
    srt.write_text(SRT, encoding="utf-8")
    _write_sapphire_ass_from_srt(srt, ass)
    text = ass.read_text(encoding="utf-8")
    assert f"Style: Default,{gold}" in text and "&H00BA520F" not in text


def test_a_channel_without_its_own_style_does_not_fall_back_to_another_channels(tmp_path, monkeypatch):
    monkeypatch.setattr(overrides, "CHANNEL_PROFILE", _profile_with(tmp_path, None))
    srt = tmp_path / "a.srt"
    srt.write_text(SRT, encoding="utf-8")
    with pytest.raises(ChannelProfileError):
        _write_sapphire_ass_from_srt(srt, tmp_path / "a.ass")


def test_the_template_ships_a_style_that_is_not_the_default_channels_host_colour():
    template = json.loads((ROOT / "assets/_template/subtitle_burn_style.json").read_text(encoding="utf-8"))
    assert template["schema_version"] == "channel-subtitle-burn-style.v1"
    assert "&H00BA520F" not in template["host"]
    assert "subtitle_burn_style" in json.loads((ROOT / "profiles/_template/profile.json").read_text())["assets"]["files"]


def _ass_typography(style: str) -> tuple[str, ...]:
    fields = style.split(",")
    assert len(fields) == 22
    return tuple(v for i, v in enumerate(fields) if i not in (2, 4))


def test_public_template_and_init_profile_match_default_channel_typography_ssot(tmp_path):
    import shutil
    from scripts.init_channel_profile import init_profile

    authority = json.loads((ROOT / "assets/lidousha/subtitle_burn_style.json").read_text(encoding="utf-8"))
    shutil.copytree(ROOT / "profiles/_template", tmp_path / "profiles/_template")
    if (ROOT / "assets/_template/title_method").is_dir():
        shutil.copytree(ROOT / "assets/_template", tmp_path / "assets/_template")
    init_profile("ake", display_name="阿珂", repo_root=tmp_path)

    candidates = [ROOT / "assets/_template/subtitle_burn_style.json", tmp_path / "assets/ake/subtitle_burn_style.json"]
    oss_template = ROOT / "docs/oss/templates/subtitle_burn_style.json"
    if oss_template.is_file():
        candidates.insert(0, oss_template)

    for path in candidates:
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert doc["schema_version"] == authority["schema_version"], path
        for role in ("host", "guest"):
            auth_fields = authority[role].split(",")
            cand_fields = doc[role].split(",")
            assert cand_fields[0] == auth_fields[0] == "Resource Han Rounded CN Heavy", (path, role)
            assert cand_fields[1] == auth_fields[1] == "84", (path, role)
            assert cand_fields[15] == auth_fields[15] == "6", (path, role)
            assert _ass_typography(doc[role]) == _ass_typography(authority[role]), (path, role)
        assert doc["host"].split(",")[4].casefold() != authority["host"].split(",")[4].casefold(), path
