"""The burned host/guest subtitle styles are the channel's own (profile asset subtitle_burn_style).

Owner 2010-05-12: a clip of another channel must not carry this channel's host subtitles."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

import scripts.apply_speaker_turn_overrides as overrides
from src.autoslice.channel_profile import ChannelProfileError
from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt

ROOT = Path(__file__).resolve().parents[1]
# The approved sapphire72 host style and v11 guest style (2009-11-11), byte for byte.
LIDOUSHA_HOST = ("Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,"
                 "0,0,0,0,100,100,0,0,1,3,2,2,60,60,40,1")
LIDOUSHA_GUEST = ("Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,"
                  "-1,0,0,0,100,100,0,0,1,3,2,2,60,60,40,1")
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
