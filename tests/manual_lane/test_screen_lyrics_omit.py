"""Offline screen survey, frame reader, speaker decisions and step-5 burn selection."""

import json
from dataclasses import replace

import pytest
from PIL import Image

from fakes import FakeRemote, make_ctx, screen_remote
from test_ocr_screen_reading import remote as remote_reader_fixture
from test_other_voices_speaker import Cpa, SINGLE

from src.autoslice.manual_lane import speaker_v8 as sv, step4_speaker as s4, step5_burn
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.srt_text import parse_srt

remote_tools = remote_reader_fixture

PANEL = [0.60, 0.72, 0.98, 0.96]
LINE = [0.65, 0.85, 0.93, 0.90]
FIRST, LAST = "我们先听一会儿。", "继续吧。"


@pytest.fixture
def no_v8(monkeypatch):
    config = replace(s4.layout(), speaker_v8={})
    monkeypatch.setattr(s4, "layout", lambda: config)
    monkeypatch.setattr(s4.session_voices, "layout", lambda: config)


def _clip(tmp_path, remote, cpa, middle):
    cues = [{"start_s": 0.0, "end_s": 2.0, "text": FIRST},
            {"start_s": 2.0, "end_s": 6.0, "text": middle},
            {"start_s": 6.0, "end_s": 8.0, "text": LAST}]
    srt = st.format_blocks(cues, labels=False)
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa, session=SINGLE, bcut_text=srt)
    st.write_track(ctx.clip_dir, cues, speakers=False)
    (ctx.clip_dir / "asr").mkdir()
    (ctx.clip_dir / "asr/bcut.srt").write_text(srt, encoding="utf-8")
    chat = ctx.clip_dir / "danmaku/lines.json"
    chat.parent.mkdir()
    chat.write_text(json.dumps([{"text": LAST, "t_s": 7.0}], ensure_ascii=False), encoding="utf-8")
    return ctx


@pytest.mark.parametrize(("lyric", "host_part", "use_ocr"), [
    ("还是会寂寞", "", False),
    ("我可以 陪你去看星星", "", True),
    ("还是会寂寞", "这句真好听", True),
])
def test_cold_start_omits_sync_lyrics_and_burns_only_host_words(
        tmp_path, monkeypatch, no_v8, remote_tools, lyric, host_part, use_ocr):
    def extract(_cut, t, path):
        color = "silver" if 2 <= t < 6 else "navy" if t < 2 else "green"
        Image.new("RGB", (100, 80), color).save(path)
        return "fixture"

    def ask(_base, _key, _image, question, *, t, **_kwargs):
        assert all(token in question for token in ("同步歌词", "无需外部视频窗口", "观众弹幕", "subtitle_regions"))
        if 2 <= t < 6:
            answer = {"video_playing": True, "video_box": PANEL, "has_burned_subtitles": True,
                      "subtitle_language": "中文", "ocr_language": "zh", "subtitle_layout": "single_centered",
                      "video_subtitle": lyric, "subtitle_regions": [{"text": lyric, "box": LINE}], "synced_lyrics": True}
        else:
            # The last cue has a chat overlay repeating the host's words and no lyric panel.
            answer = {"video_playing": False, "video_subtitle": "", "subtitle_language": "无"}
        return json.dumps(answer, ensure_ascii=False)

    def ocr(_model, frames):
        if not use_ocr:
            return None
        rows = []
        for frame in frames:
            t = frame["t"]
            boxes = [{"text": lyric, "box": LINE, "score": 0.99}] if 2 <= t < 6 else []
            if t >= 6:
                boxes = [{"text": LAST, "box": [0.03, 0.42, 0.28, 0.48], "score": 0.99}]
            rows.append(dict(frame, boxes=boxes))
        return {"frames": rows}

    def run(name, _body, remote):
        assert name in ("s4-screen-screen", "s4-screen-cue")
        mode = name.removeprefix("s4-screen-")
        request = tmp_path / f"{mode}-frames.json"
        request.write_bytes(remote.files[f"/r/clip/speaker/{request.name}"])
        output = tmp_path / f"{mode}-out.json"
        remote_tools.read_screen_subtitles.main(["reader", "cut", str(request.with_suffix("")), str(request), str(output)])
        remote.files[f"/r/clip/speaker/{output.name}"] = output.read_bytes()
        return RemoteResult(0, "", "")

    monkeypatch.setattr(remote_tools.pick_frame, "extract", extract)
    monkeypatch.setattr(remote_tools.pick_frame, "ask", ask)
    monkeypatch.setattr(remote_tools.ocr_frames, "read_batch", ocr)
    monkeypatch.setattr(s4, "_v8_predictions", lambda _: pytest.fail("unexpected voiceprint call"))
    monkeypatch.setattr(s4, "_inclip_after_fused", lambda *_: pytest.fail("unexpected in-clip voiceprint call"))
    reply = [{"n": 3, "speaker": "不确定", "evidence": "无", "reason": "只看到观众弹幕"}]
    if host_part:
        reply.append({"n": 2, "speaker": sv.HOST, "evidence": "语境", "host_part": host_part, "reason": "主播评论歌曲"})
    cpa, remote = Cpa(reply), FakeRemote(on_script=run)
    middle = f"{lyric}。{host_part}。" if host_part else lyric
    ctx = _clip(tmp_path, remote, cpa, middle)

    outcome = s4.step4_speaker(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert [name for name, _ in remote.scripts] == ["s4-screen-screen", "s4-screen-cue"]
    assert [item["call_id"] for item in cpa.asked] == (["speaker-video"] if host_part else [])
    assert any("no_v8_screen_subtitles" in line for line in outcome.process)
    decision = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    rows = decision["cues"]
    assert decision["video_subtitled"] and all(row["units"] == 0 and row["host_prob"] is None for row in rows)
    assert rows[0]["speaker"] == rows[2]["speaker"] == sv.HOST
    assert rows[0]["watch_display"] == rows[2]["watch_display"] == "host"
    assert set(rows[1]["screen_subtitles"]) == {lyric}
    readings = json.loads((ctx.clip_dir / "speaker/cue-readings.json").read_text(encoding="utf-8"))["frames"]
    lyric_reads = [r for r in readings if r.get("video_subtitle") == lyric]
    assert len(lyric_reads) >= 4 and all(r.get("synced_lyrics") for r in lyric_reads)
    assert {r["source"] for r in lyric_reads} == {"local_ocr" if use_ocr else "vision"}
    if host_part:
        assert rows[1]["watch_display"] == "host" and rows[1]["burned_text"] == host_part + "。"
    else:
        assert rows[1]["watch_display"] == "omit" and rows[1]["on_screen"] == 1.0
    burned = parse_srt(step5_burn._burned_lines(ctx).read_text(encoding="utf-8"))
    expected = [FIRST, host_part + "。", LAST] if host_part else [FIRST, LAST]
    assert [cue["text"] for cue in burned] == [f"[{sv.HOST}] {line}" for line in expected]


def test_an_unsubtitled_player_still_requires_v8(tmp_path):
    # Keep this C2 test name for the pairing gate. An actually configured v8 failure still stops.
    def voiceprint_failure(name, _body, _remote):
        assert name == "s4-speaker-v8"
        return RemoteResult(1, "SPEAKER_EMBED_FAILED", "embedding process exited")

    assert all(s4.layout().speaker_v8.values())
    cpa, remote = Cpa([]), screen_remote(on_other=voiceprint_failure)
    outcome = s4.step4_speaker(_clip(tmp_path, remote, cpa, "画外声音"))
    assert not outcome.ok and outcome.reason == "SPEAKER_V8_FAILED"
    assert [name for name, _ in remote.scripts] == ["s4-screen-screen", "s4-speaker-v8"]
    assert cpa.asked == []


def test_an_unsubtitled_player_reviews_every_cue_without_v8(tmp_path, no_v8, monkeypatch):
    def unexpected_v8(_ctx):
        pytest.fail("unexpected voiceprint call")

    monkeypatch.setattr(s4, "_v8_predictions", unexpected_v8)
    middle = "我奉城主之命守住这座桥。"
    reply = [{"n": 1, "speaker": sv.HOST, "evidence": "语境", "reason": "主播让观众先听"},
             {"n": 2, "speaker": sv.GUEST_LABEL, "evidence": "画内角色对白", "quote": "我奉城主之命守住这座桥"},
             {"n": 3, "speaker": sv.HOST, "evidence": "语境", "reason": "主播恢复解说"}]
    cpa, remote = Cpa(reply), screen_remote()
    ctx = _clip(tmp_path, remote, cpa, middle)

    outcome = s4.step4_speaker(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert [name for name, _ in remote.scripts] == ["s4-screen-screen", "s4-screen-cue"]
    assert [item["call_id"] for item in cpa.asked] == ["speaker-video"]
    prompt = cpa.asked[0]["prompt"]
    for i, text in enumerate((FIRST, middle, LAST), 1):
        assert f"{i} [?] {text}" in prompt and f"{i}「{text}」：声纹无可用证据" in prompt
    rows = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["cues"]
    assert all(row["units"] == 0 and row["host_prob"] is None and row["speaker_confidence"] == "低" for row in rows)
    assert all(row["speaker_why"] == "未配置声纹工作区" and not row["screen_subtitles"] for row in rows)
    cues = parse_srt((ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))
    assert [cue["text"] for cue in cues] == [f"[{sv.HOST}] {FIRST}", f"[{sv.GUEST_LABEL}] {middle}", f"[{sv.HOST}] {LAST}"]
