"""Tests for per-channel configurable causal delay X and BGM song-lyrics crawler deduplication."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import FakeRemote, make_ctx
from test_other_voices_speaker import Cpa, SINGLE
from src.autoslice.manual_lane import bgm_lyrics, channel, evidence_attach, speaker_v8 as sv, step4_speaker as s4, step5_burn, subtitle_track as st
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.srt_text import parse_srt


def test_per_channel_read_aloud_min_delay_s_respects_profile_env_and_physical_floor(monkeypatch: pytest.MonkeyPatch):
    assert channel.read_aloud_min_delay_s() == 2.0
    cue = {"id": 1, "start_s": 10.0, "end_s": 12.0, "text": "那么枝瑾今天有什么目标呢"}
    xml_row_1_3s_before_end = {"t_s": 10.7, "text": "那么枝堇今天有什么目标呢"}
    screen_row_at_end = {"t_s": 12.2, "end_t_s": 16.0, "text": "那么枝堇今天有什么目标呢", "clock": "screen"}

    assert evidence_attach.read_aloud_hit(cue, [xml_row_1_3s_before_end]) is None
    assert evidence_attach.read_aloud_hit(cue, [screen_row_at_end]) is not None

    monkeypatch.setenv("MANUAL_LANE_READ_ALOUD_MIN_DELAY_S", "1.2")
    assert channel.read_aloud_min_delay_s() == 1.2
    hit = evidence_attach.read_aloud_hit(cue, [xml_row_1_3s_before_end])
    assert hit is not None and hit["text"] == "那么枝堇今天有什么目标呢"

    monkeypatch.setenv("MANUAL_LANE_READ_ALOUD_MIN_DELAY_S", "0.1")
    assert channel.read_aloud_min_delay_s() == 0.8
    echo_row = {"t_s": 11.6, "text": "那么枝堇今天有什么目标呢"}
    assert evidence_attach.read_aloud_hit(cue, [echo_row]) is None


def test_bgm_lyrics_crawler_verifies_against_screen_and_omits_lagging_lyric_for_lidousha_with_v8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cues = [
        {"start_s": 0.0, "end_s": 2.0, "text": "我们先聊会儿天。"},
        {"start_s": 2.0, "end_s": 6.0, "text": "早知道是这样像梦一场"},
        {"start_s": 6.0, "end_s": 8.0, "text": "刚才说到哪儿了。"},
    ]
    srt = st.format_blocks(cues, labels=False)
    cpa = Cpa([])

    def on_script(name, _body, rem):
        rd = ctx.remote_dir
        if name == "s4-screen-screen":
            doc = {"model": "gpt-6.2-sol", "calls": [], "frames": [
                {"id": "s0", "t": 1.0, "ok": True, "video_playing": True, "video_box": [0.6, 0.8, 0.98, 0.96],
                 "has_burned_subtitles": True, "synced_lyrics": True, "video_subtitle": "还是会寂寞",
                 "subtitle_regions": [{"text": "还是会寂寞", "box": [0.62, 0.85, 0.95, 0.92]}], "source": "local_ocr"},
            ]}
            rem.files[f"{rd}/speaker/screen-out.json"] = json.dumps(doc, ensure_ascii=False).encode()
            return RemoteResult(0, "", "")
        if name == "s4-screen-cue":
            doc = {"model": "gpt-6.2-sol", "calls": [], "frames": [
                {"id": "c0-0", "t": 1.0, "ok": True, "video_playing": False, "video_subtitle": "", "source": "local_ocr"},
                {"id": "c1-0", "t": 3.0, "ok": True, "video_playing": True, "has_burned_subtitles": True, "synced_lyrics": True,
                 "video_subtitle": "还是会寂寞", "subtitle_regions": [{"text": "还是会寂寞", "box": [0.62, 0.85, 0.95, 0.92]}], "source": "local_ocr"},
                {"id": "c2-0", "t": 7.0, "ok": True, "video_playing": False, "video_subtitle": "", "source": "local_ocr"},
            ]}
            rem.files[f"{rd}/speaker/cue-out.json"] = json.dumps(doc, ensure_ascii=False).encode()
            return RemoteResult(0, "", "")
        pytest.fail(f"Unexpected remote script: {name}")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=on_script), cpa=cpa, session=SINGLE, bcut_text=srt)
    st.write_track(ctx.clip_dir, cues, speakers=False)
    (ctx.clip_dir / "asr").mkdir(exist_ok=True)
    (ctx.clip_dir / "asr/bcut.srt").write_text(srt, encoding="utf-8")

    cid = ctx.state.data["clip"]["cid"]
    units = [
        {"id": "u0", "seg": cid, "s": 0, "e": 2000},
        {"id": "u1", "seg": cid, "s": 2000, "e": 6000},
        {"id": "u2", "seg": cid, "s": 6000, "e": 8000},
    ]
    preds = {
        "u0": {"probs": {sv.HOST: 0.95, "other": 0.05}},
        "u1": {"probs": {sv.HOST: 0.08, "other": 0.92}},
        "u2": {"probs": {sv.HOST: 0.96, "other": 0.04}},
    }
    monkeypatch.setattr(s4, "_v8_predictions", lambda _ctx: (units, preds, "test_v8_units"))
    monkeypatch.setattr(s4, "_inclip_after_fused", lambda *_a: [])

    def fake_http_json(url: str):
        assert "lrclib.net" in url
        return [{"trackName": "还是会寂寞", "artistName": "陈绮贞", "plainLyrics": "[00:10.00] 还是会寂寞\n[00:15.00] 早知道是这样 像梦一场\n[00:20.00] 我才不会把爱都放在同一个地方"}]

    orig_resolve = bgm_lyrics.resolve_for_clip
    monkeypatch.setattr(bgm_lyrics, "resolve_for_clip", lambda c, sf, cf: orig_resolve(c, sf, cf, http_json=fake_http_json))

    outcome = s4.step4_speaker(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert cpa.asked == []
    decision = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    rows = decision["cues"]
    assert rows[1]["watch_display"] == "omit"
    burned = parse_srt(step5_burn._burned_lines(ctx).read_text(encoding="utf-8"))
    assert [c["text"] for c in burned] == [f"[{sv.HOST}] 我们先聊会儿天。", f"[{sv.HOST}] 刚才说到哪儿了。"]


def test_bgm_lyrics_crawler_rejects_unrelated_search_hit():
    doc = bgm_lyrics.resolve_for_clip(
        None,
        [{"ok": True, "synced_lyrics": True, "video_subtitle": "完全不同的一句歌词"}],
        [],
        http_json=lambda _url: [{"trackName": "无关歌曲", "artistName": "歌手", "plainLyrics": "今天天气真不错\n我们一起去散步"}],
    )
    assert doc["matched"] is False and doc["lines"] == []
