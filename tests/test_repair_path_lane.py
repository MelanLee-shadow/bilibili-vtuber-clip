"""Offline lane regressions; synthetic bytes are not publication acceptance."""
from __future__ import annotations


import pytest

from src.autoslice.title_policy import publish_title_policy_violations

TALK = "【李豆沙】请求抱抱，怎么还要加一句咬一下？"
SONG = "【李豆沙】豆沙歌，《失眠飞行》"
NEW_SONG = "【李豆沙】豆沙歌，《晴天》"


@pytest.mark.parametrize("title,lane,code", [
    (TALK, "song", "song_catalog_title_not_exact"),
    (SONG, "talk", "talk_title_uses_song_prefix"),
    (SONG + "，多余钩子", "song", "song_catalog_title_not_exact"),
])
def test_lane_specific_title_rejections_stay_strict(title, lane, code):
    assert code in publish_title_policy_violations(title, lane=lane)
