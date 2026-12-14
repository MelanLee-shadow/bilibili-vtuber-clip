"""A channel's uploads join its own collections and carry its own description lines, never another channel's
(owner 礼墨sumi的切片上传到单独的合集，叫做流水线验证，简介上也要写明…)."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.autoslice import clip_profile, upload_description
from src.autoslice.channel_profile import load_channel_profile

ROOT = Path(__file__).resolve().parents[1]
PROBE = ("import json; from src.autoslice import clip_profile as c, upload_description as u; "
         "print(json.dumps([dict(c.SEASON_TITLES), c.season_ids(), u.description_for_title('t')], ensure_ascii=False))")


def _as(profile: str) -> list:
    env = {**os.environ, "AUTOSLICE_PROFILE": profile}
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_the_default_channel_keeps_its_collections_and_lines():
    titles, ids, desc = _as("lidousha")
    assert titles == {"talk": "小李切片", "song": "小李歌唱", "independent_related": "李豆沙相关"}
    assert ids["talk"] == {"season_id": 8383206, "section_id": 9320779}
    assert "李豆沙直播间：https://live.bilibili.com/22966160" in desc


def test_sumi_goes_to_the_pipeline_check_collection_with_its_own_lines():
    titles, ids, desc = _as("sumi")
    assert titles == {"talk": "流水线验证"} and ids == {"talk": {"season_id": 9576807, "section_id": 10734411}}
    assert "检验流水线在换Profile时能否正常切片" in desc and "live.bilibili.com/23222837" in desc
    assert "李豆沙" not in desc and "22966160" not in desc
    assert "看过后上传" not in desc       # the channel's request这句话在简介中不要出现


@pytest.mark.parametrize("profile, room, uid", [("sumire", "1727076670", "1150976664"), ("huali", "1820703922", "1048135385")])
def test_other_validation_channels_share_the_pipeline_check_collection_with_their_own_lines(profile, room, uid):
    titles, ids, desc = _as(profile)
    assert titles == {"talk": "流水线验证"} and ids == {"talk": {"season_id": 9576807, "section_id": 10734411}}
    assert f"live.bilibili.com/{room}" in desc and f"space.bilibili.com/{uid}" in desc and "检验流水线在换Profile" in desc
    assert [w for w in ("李豆沙", "22966160", "礼墨", "23222837", "看过后上传") if w in desc] == []


def test_another_channel_without_its_own_files_has_no_collection_and_no_lines(monkeypatch):
    bare = load_channel_profile(ROOT)
    files = {k: v for k, v in bare.asset_files.items() if k not in ("season_routes", "upload_description")}
    other = dataclasses.replace(bare, profile_id="other", asset_files=files)
    monkeypatch.setattr("src.autoslice.channel_profile.load_channel_profile", lambda *_a, **_k: other)
    assert clip_profile._channel_season_routes() == {}
    assert upload_description._channel_lines() == []


def test_the_host_under_any_of_her_names_is_never_a_partner():
    """sumi: prefix 【礼墨Sumi】, prompts call her 礼墨; the model listed 礼墨 on stage -> 【礼墨Sumi×礼墨】 ."""
    probe = ("import json; from src.autoslice import channel_envelope as e; from src.autoslice.manual_lane import step6_title as s;"
             "ok = 0\ntry:\n e.render_talk_title_prefix(['礼墨'])\nexcept e.EnvelopeError as x:\n ok = str(x)\n"
             "print(json.dumps([sorted(e.HOST_NAMES), ok, e.render_talk_title('正文', [n for n in ['礼墨', '礼墨Sumi'] if n not in e.HOST_NAMES])], ensure_ascii=False))")
    env = {**os.environ, "AUTOSLICE_PROFILE": "sumi"}
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    names, refused, title = json.loads(out.stdout)
    assert {"礼墨", "礼墨Sumi"} <= set(names) and refused == "TALK_PARTNER_IS_HOST" and title == "【礼墨Sumi】正文"
