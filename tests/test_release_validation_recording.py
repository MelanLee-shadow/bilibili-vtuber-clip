"""scripts/release_validation_recording.py: a validation channel's recordings go only after its clip is online."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_validation_recording",
                                              ROOT / "scripts" / "release_validation_recording.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def _channel():
    identity = json.loads((ROOT / "profiles" / "sumire" / "profile.json").read_text(encoding="utf-8"))["identity"]
    talk = tool._profile("sumire")[1]
    return identity, talk


def _view(**over):
    identity, talk = _channel()
    data = {"title": f"【{identity['display_name']}】一条片", "ugc_season": {"id": talk["season_id"]}}
    data.update(over)
    return lambda bvid: data


def _recordings(tmp_path: Path) -> Path:
    identity, _ = _channel()
    day = tmp_path / "Videos" / identity["room_id"] / "2026-11-15"
    day.mkdir(parents=True)
    for name in ("a.flv", "a.xml"):
        (day / name).write_bytes(b"x")
    return day.parent


def test_released_only_with_a_public_clip_in_the_validation_collection(tmp_path):
    recordings = _recordings(tmp_path)
    assert tool.problems("sumire", "BV1x", recordings, view=_view()) == []
    calls = []
    deleted = tool.release("sumire_recorder", recordings, "BV1x", run=calls.append)
    assert [c[:2] for c in calls] == [["docker", "update"], ["docker", "stop"]]
    assert sorted(p.name for p in deleted) == ["a.flv", "a.xml"]
    assert not list(recordings.rglob("*.flv"))


@pytest.mark.parametrize("view, reason", [
    (lambda bvid: None, "还没有公开"),
    (_view(ugc_season=None), "不在合集"),
    (_view(title="别人的片"), "标题不含"),
])
def test_refused_until_the_clip_is_online(tmp_path, view, reason):
    recordings = _recordings(tmp_path)
    found = tool.problems("sumire", "BV1x", recordings, view=view)
    assert any(reason in f for f in found)
    assert list(recordings.rglob("*.flv"))


def test_refused_for_another_rooms_recordings(tmp_path):
    other = tmp_path / "Videos" / "22966160"
    other.mkdir(parents=True)
    assert any("不是 sumire 的直播间" in f for f in tool.problems("sumire", "BV1x", other, view=_view()))


def test_refused_for_a_channel_that_is_not_a_validation_channel(tmp_path, monkeypatch):
    identity, talk = _channel()
    monkeypatch.setattr(tool, "_profile", lambda pid: (identity, {**talk, "season_title": "李豆沙切片"}))
    assert any("不是验证频道" in f for f in tool.problems("sumire", "BV1x", _recordings(tmp_path), view=_view()))
