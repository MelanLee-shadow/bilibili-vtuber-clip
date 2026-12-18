"""Regression tests for full-session SC lookback, trim SC/song-request priors, watched-video MOSS voiceprint & staff canon."""
from __future__ import annotations

import json
from pathlib import Path

from src.autoslice.manual_lane.recorder_events import SESSION_SC_LOOKBACK_S
from src.autoslice.manual_lane import evidence_attach, read_aloud_copy, step4_speaker, trim, writing_canon
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState


def test_full_session_sc_lookback_vs_short_ordinary_danmaku():
    assert SESSION_SC_LOOKBACK_S >= 86_400.0
    cue = {"start_s": 5.5, "end_s": 9.0, "text": "众所周知，三人组是aww，lmsm和礼小虎，以及宠物位lds"}
    queued_sc = {"t_s": -2433.5, "type": "sc", "sender": "夜行行行行", "text": "众所周知，三人组是aww，lmsm和礼小虎，以及宠物位lds"}
    old_dm = {"t_s": -2433.5, "text": "众所周知，三人组是aww，lmsm和礼小虎，以及宠物位lds"}
    future_sc = {"t_s": 25.0, "type": "sc", "sender": "夜行行行行", "text": "众所周知，三人组是aww，lmsm和礼小虎，以及宠物位lds"}

    assert read_aloud_copy._in_window(queued_sc, 0.0, 5.5) is True
    assert read_aloud_copy._in_window(old_dm, 0.0, 5.5) is False
    assert read_aloud_copy._in_window(future_sc, 0.0, 5.5) is False

    ranked = evidence_attach.danmaku_for_cue(cue, [queued_sc, old_dm, future_sc], [cue["text"]])
    assert len(ranked) == 1 and "夜行行行行" in ranked[0]["text"]


def test_trim_prompt_treats_sc_equally_and_marks_song_requests_as_topic_prior():
    rendered = trim.prompt("看图吐槽熊猫大胃袋", "10.0s SC 十麻乃 想听 ただ君に晴れ", [{"start_s": 0.0, "end_s": 2.0, "text": "这是啥呀"}])
    assert "SC 与普通弹幕地位平等" in rendered
    assert "点歌 / 记歌单" in rendered
    assert trim.TOPIC_MAX_SHARE == 0.5


def test_writing_canon_finds_staff_variant_stuff():
    hits = writing_canon.find("嗯，男stuff也不会觉得帅")
    assert any(h.canonical == "staff" and h.written == "stuff" for h in hits)


def test_video_moss_evidence_breaks_closed_set_v8_tie_on_external_voice(tmp_path: Path, monkeypatch):
    clip_dir = tmp_path / "clips" / "c1"
    (clip_dir / "witness").mkdir(parents=True)
    moss_doc = {
        "status": "OK",
        "segments": [
            {"start_ms": 0, "end_ms": 2000, "speaker": "S01", "text": "看一下"},
            {"start_ms": 5000, "end_ms": 7000, "speaker": "S02", "text": "巨型蟑螂家家都有"},
            {"start_ms": 8000, "end_ms": 11000, "speaker": "S02", "text": "在广东"},
            {"start_ms": 9500, "end_ms": 11000, "speaker": "S01", "text": "老广出来说话"},
        ],
    }
    (clip_dir / "witness/moss.json").write_text(json.dumps(moss_doc, ensure_ascii=False), encoding="utf-8")
    st = ClipState.create(
        tmp_path / "state" / "c1.json",
        clip={"cid": "c1", "recording_date": "2026-12-09", "source_name": "a.flv", "start_ms": 0, "end_ms": 12000,
              "start_cue": 1, "end_cue": 3, "proposal": {"start_cue": 1, "end_cue": 3}, "hook": "h",
              "mac_bcut_srt": "b.srt", "remote_dir": "/tmp/r"},
        session={"recording_date": "2026-12-09", "speaker_mode": "uniform_host", "participants": [["李豆沙"]]},
    )
    ctx = Ctx(state=st, session=st.data["session"], clip_dir=clip_dir, remote_dir="/tmp/r", adapters=None)  # type: ignore[arg-type]
    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)
    monkeypatch.setattr(
        step4_speaker,
        "_moss_voiceprint_names",
        lambda _ctx, _segs: {
            "S01": {"speaker": "李豆沙", "cos": 0.76},
            "S02": {"speaker": "连线", "cos": 0.14},
        },
    )
    final_cues = [
        {"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "看一下"},
        {"id": 2, "start_s": 5.0, "end_s": 7.0, "text": "巨型蟑螂家家都有"},
        {"id": 3, "start_s": 8.0, "end_s": 11.0, "text": "在广东，老广出来说话"},
    ]
    fused = [
        {"start_ms": 0, "end_ms": 2000, "speaker": "李豆沙", "host_prob": 0.98, "v8_mid": "", "units": 2},
        {"start_ms": 5000, "end_ms": 7000, "speaker": "连线", "host_prob": 0.42, "v8_mid": "tie", "units": 2, "speaker_why": "v8 0.42"},
        {"start_ms": 8000, "end_ms": 11000, "speaker": "李豆沙", "host_prob": 0.79, "v8_mid": "", "units": 3},
    ]
    notes, summary = step4_speaker._video_moss_evidence(ctx, final_cues, fused)  # type: ignore[arg-type]
    assert "纠偏 v8 闭集平局/误判 1 句" in summary
    assert fused[1]["speaker"] == "连线" and fused[1]["v8_mid"] == "" and fused[1]["label_from"] == "moss"
    assert "MOSS分簇声纹：连线" in notes[1]
    assert "MOSS句内分段：" in notes[2]


def test_video_open_set_voiceprint_overrides_closed_set_v8_false_host_on_male_voice(tmp_path: Path, monkeypatch):
    clip_dir = tmp_path / "clips" / "c2"
    (clip_dir / "witness").mkdir(parents=True)
    moss_doc = {
        "status": "OK",
        "segments": [
            {"start_ms": 0, "end_ms": 2000, "speaker": "S01", "text": "看一下"},
            {"start_ms": 4000, "end_ms": 6000, "speaker": "S02", "text": "街坊挑晚饭"},
        ],
    }
    (clip_dir / "witness/moss.json").write_text(json.dumps(moss_doc, ensure_ascii=False), encoding="utf-8")
    st = ClipState.create(
        tmp_path / "state" / "c2.json",
        clip={"cid": "c2", "recording_date": "2026-12-09", "source_name": "a.flv", "start_ms": 0, "end_ms": 10000,
              "start_cue": 1, "end_cue": 3, "proposal": {"start_cue": 1, "end_cue": 3}, "hook": "h",
              "mac_bcut_srt": "b.srt", "remote_dir": "/tmp/r"},
        session={"recording_date": "2026-12-09", "speaker_mode": "uniform_host", "participants": [["李豆沙"]]},
    )
    ctx = Ctx(state=st, session=st.data["session"], clip_dir=clip_dir, remote_dir="/tmp/r", adapters=None)  # type: ignore[arg-type]
    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)
    monkeypatch.setattr(
        step4_speaker,
        "_moss_voiceprint_names",
        lambda _ctx, _segs: {"S01": {"speaker": "李豆沙", "cos": 0.76}, "S02": {"speaker": "连线", "cos": 0.12}},
    )
    final_cues = [
        {"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "看一下"},
        {"id": 2, "start_s": 4.0, "end_s": 6.0, "text": "街坊挑晚饭"},
        {"id": 3, "start_s": 7.0, "end_s": 9.0, "text": "水母载客"},
    ]
    fused = [
        {"start_ms": 0, "end_ms": 2000, "speaker": "李豆沙", "host_prob": 0.98, "host_cos": 0.75, "v8_mid": "", "units": 2},
        {"start_ms": 4000, "end_ms": 6000, "speaker": "李豆沙", "host_prob": 0.71, "host_cos": 0.13, "v8_mid": "", "units": 2, "on_screen": 1.0},
        {"start_ms": 7000, "end_ms": 9000, "speaker": "李豆沙", "host_prob": 0.72, "host_cos": 0.11, "v8_mid": "", "units": 2, "on_screen": 1.0},
    ]
    notes, summary = step4_speaker._video_moss_evidence(ctx, final_cues, fused)  # type: ignore[arg-type]
    assert "纠偏 v8 闭集平局/误判 2 句" in summary
    assert fused[1]["speaker"] == "连线" and fused[1]["label_from"] == "moss"
    assert fused[2]["speaker"] == "连线" and fused[2]["label_from"] == "campp_cos"
    assert "本句开集声纹余弦 0.13" in notes[1]


def test_writing_canon_keeps_stuff_on_read_aloud_danmaku_card_but_protects_own_speech_for_staff(tmp_path: Path):
    clip_dir = tmp_path / "clip"
    (clip_dir / "danmaku").mkdir(parents=True)
    (clip_dir / "asr").mkdir(parents=True)
    (clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 5.0, "text": "男stuff也不会觉得帅"}], ensure_ascii=False), encoding="utf-8"
    )
    cues = [
        {"start_s": 1.0, "end_s": 4.0, "text": "好怕男stuff说帅"},
        {"start_s": 8.0, "end_s": 11.0, "text": "嗯，男stuff也不会觉得帅"},
    ]
    copied = writing_canon._copied_positions(clip_dir, cues)  # type: ignore[arg-type]
    assert 1 not in copied
    assert 2 in copied
    joined_2 = writing_canon.join_lines(cues[1]["text"])
    stuff_pos = joined_2.index("stuff")
    assert all((stuff_pos + k) in copied[2] for k in range(len("stuff")))
