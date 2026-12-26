"""Property, contract, and integration tests for Title-Cover V2:
1. Direct pre-intro cut-media prosody extraction (`title_prosody`): reads Step 2's pre-intro `cut/cut.*` directly,
   never touches post-intro `burn/final.mp4` or `pkg/final.mp4`, imports cleanly without `numpy` at module top level,
   handles tightly cut (<10% silence) soft speech & quiet voice drops, and suppresses non-periodic noise.
2. `@hypothesis.given` property tests exercising `@require` / `@ensure` invariants across all public entrypoints for
   `contract-gate verify` (with deterministic fallback when `hypothesis` is absent in minimal CI venvs).
3. Lexical-prosodic isolation & objective acoustic wording: prosody cues reach only `title-read-1` and `title` writer
   prompts (never blind reads or judges), and `term:大果` reaches standalone cover blind-read glossaries.
4. Same-round blind-read fallback across >JUDGED_PER_ROUND blind-read rejections and zero sample hardcoding in code/prompts.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import wave

import numpy as np
from fakes import READING, FakeCpa, FakeRemote, make_ctx

from src.autoslice.manual_lane import channel, cover_blind_read, stage_impl as si, subtitle_track, title_prosody
from src.autoslice.manual_lane.adapters import Adapters, LocalRemote
from src.autoslice.manual_lane.runner import StepOutcome

try:
    from hypothesis import given, settings, strategies as st
except ImportError:

    class _DummySt:
        @staticmethod
        def floats(**_kw: object) -> float:
            return 280.0

        @staticmethod
        def integers(**_kw: object) -> int:
            return 3

        @staticmethod
        def text(**_kw: object) -> str:
            return "好困啊，晚上好！"

    st = _DummySt()  # type: ignore[assignment]

    def settings(**_kw: object) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return lambda fn: fn

    def given(**kw: object) -> Callable[[Callable[..., Any]], Callable[[], None]]:
        defaults = {"f0_hz": 280.0, "gain": 0.14, "n_cues": 3, "raw_text": "好困啊，晚上好！"}

        def deco(fn: Callable[..., Any]) -> Callable[[], None]:
            call_kw = {k: defaults.get(k, v) for k, v in kw.items()}

            def run_once() -> None:
                fn(**call_kw)

            run_once.__name__ = fn.__name__
            return run_once

        return deco


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -0.99, 0.99)
    pcm16 = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def _harmonic_tone(duration_s: float, f0_hz: float, amp: float, *, high_harm: float, sr: int = 16_000) -> np.ndarray:
    t = np.arange(int(round(duration_s * sr)), dtype=np.float32) / float(sr)
    sig = np.sin(2.0 * math.pi * f0_hz * t) + 0.35 * np.sin(2.0 * math.pi * 2.0 * f0_hz * t)
    if high_harm > 0.0:
        for mult in (5.0, 7.0, 9.0):
            if mult * f0_hz < sr * 0.45:
                sig = sig + high_harm * np.sin(2.0 * math.pi * mult * f0_hz * t)
    sig = sig / (float(np.max(np.abs(sig))) + 1e-9)
    return (amp * sig).astype(np.float32)


def _soft_drowsy_clip_pcm(sr: int = 16_000) -> tuple[np.ndarray, list[subtitle_track.TrackCue]]:
    noise = np.random.default_rng(7).normal(0.0, 0.0004, int(16.0 * sr)).astype(np.float32)
    cues: list[subtitle_track.TrackCue] = [
        {"start_s": 0.5, "end_s": 4.0, "speaker": None, "text": "好困啊我想睡了"},
        {"start_s": 4.8, "end_s": 8.6, "speaker": None, "text": "刚刚差点醒不过来"},
        {"start_s": 9.4, "end_s": 12.6, "speaker": None, "text": "不要走啊"},
        {"start_s": 13.0, "end_s": 15.5, "speaker": None, "text": "再陪一会儿"},
    ]
    for idx, cue in enumerate(cues):
        i0 = int(float(cue["start_s"]) * sr)
        i1 = int(float(cue["end_s"]) * sr)
        tone = _harmonic_tone((i1 - i0) / sr, 305.0 + 6.0 * idx, 0.038, high_harm=0.01, sr=sr)
        if idx == 2:
            mid = len(tone) // 2
            tone[mid - int(0.65 * sr) : mid + int(0.65 * sr)] *= 0.01
        noise[i0 : i0 + len(tone)] += tone
    return noise, cues


def test_reads_pre_intro_cut_media_directly_and_ignores_post_intro_final_media(tmp_path: Path) -> None:
    remote_root = tmp_path / "remote_media"
    remote_root.mkdir(parents=True)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.remote_dir = str(remote_root)
    ctx.adapters = Adapters(
        remote=LocalRemote(scripts_dir=str(tmp_path / "steps")),
        cpa=ctx.adapters.cpa,
        danmaku=ctx.adapters.danmaku,
    )

    for rel in ("burn/final.mp4", "pkg/final.mp4"):
        p = ctx.clip_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"post-intro-media")
        rp = remote_root / rel
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_bytes(b"remote-post-intro-media")
    (ctx.clip_dir / "burn/intro_result.json").write_text(
        json.dumps({"status": "PREPENDED", "intro_offset_ms": 3134}), encoding="utf-8"
    )
    assert title_prosody.resolve_audio_source(ctx) is None

    remote_cut = remote_root / "cut/cut.mp4"
    remote_cut.parent.mkdir(parents=True, exist_ok=True)
    remote_cut.write_bytes(b"pre-intro-cut")
    assert title_prosody.resolve_audio_source(ctx) == remote_cut


def test_title_prosody_imports_cleanly_when_numpy_is_unavailable() -> None:
    repo = Path(channel.__file__).resolve().parents[3]
    code = (
        "import builtins\n"
        "orig = builtins.__import__\n"
        "def block_numpy(name, *a, **kw):\n"
        "    if name == 'numpy' or name.startswith('numpy.'):\n"
        "        raise ModuleNotFoundError('No module named numpy')\n"
        "    return orig(name, *a, **kw)\n"
        "builtins.__import__ = block_numpy\n"
        "import src.autoslice.manual_lane.title_prosody as tp\n"
        "assert tp.reading_block(None) == ''\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_tightly_edited_low_silence_clip_does_not_collapse_and_detects_quiet_voice_drop() -> None:
    sr = 16_000
    buf = np.random.default_rng(19).normal(0.0, 0.0002, int(12.0 * sr)).astype(np.float32)
    cues: list[subtitle_track.TrackCue] = [
        {"start_s": 0.2, "end_s": 3.0, "speaker": None, "text": "刚刚去倒水忘了"},
        {"start_s": 3.2, "end_s": 6.0, "speaker": None, "text": "结果水杯落下了"},
        {"start_s": 6.3, "end_s": 9.0, "speaker": None, "text": "不要唱哄睡的歌"},
        {"start_s": 9.2, "end_s": 11.7, "speaker": None, "text": "我不想这么早下播"},
    ]
    amps = [0.042, 0.040, 0.044, 0.014]
    for idx, (cue, amp) in enumerate(zip(cues, amps, strict=True)):
        i0, i1 = int(float(cue["start_s"]) * sr), int(float(cue["end_s"]) * sr)
        tone = _harmonic_tone((i1 - i0) / sr, 308.0 + 4.0 * idx, amp, high_harm=0.01, sr=sr)
        buf[i0 : i0 + len(tone)] += tone

    summary = title_prosody.analyze_pcm(buf, cues, sr=sr)
    assert summary is not None
    assert summary.overall_kind == "soft_low"
    by_cue = {c.cue_number: c.description for c in summary.cues}
    assert 4 in by_cue and "压低变轻" in by_cue[4]
    for psych_word in ("心虚", "低落", "困倦迷糊"):
        assert psych_word not in summary.overall_line
        assert all(psych_word not in d for d in by_cue.values())


def test_energetic_state_cue_shifts_and_low_snr_suppression() -> None:
    sr = 16_000
    buf = np.random.default_rng(11).normal(0.0, 0.0005, int(10.0 * sr)).astype(np.float32)
    cues: list[subtitle_track.TrackCue] = [
        {"start_s": 0.4, "end_s": 2.2, "speaker": None, "text": "今天大家精神怎么样快来听我说"},
        {"start_s": 2.5, "end_s": 4.0, "speaker": None, "text": "什么叫根本打不过啊"},
        {"start_s": 4.4, "end_s": 6.2, "speaker": None, "text": "其实我平时真的特别厉害的吧"},
        {"start_s": 6.6, "end_s": 8.4, "speaker": None, "text": "后面那句我突然忘了是什么"},
    ]
    specs = [
        (285.0, 0.22, 0.45),
        (540.0, 0.65, 0.65),
        (435.0, 0.24, 0.45),
        (295.0, 0.06, 0.30),
    ]
    for cue, (f0, amp, harm) in zip(cues, specs, strict=True):
        i0, i1 = int(float(cue["start_s"]) * sr), int(float(cue["end_s"]) * sr)
        tone = _harmonic_tone((i1 - i0) / sr, f0, amp, high_harm=harm, sr=sr)
        buf[i0 : i0 + len(tone)] += tone

    summary = title_prosody.analyze_pcm(buf, cues, sr=sr)
    assert summary is not None
    assert summary.overall_kind == "energetic"
    by_cue = {c.cue_number: c.description for c in summary.cues}
    assert 2 in by_cue and "拔高" in by_cue[2]
    assert 4 in by_cue and "压低变轻" in by_cue[4]

    only_noise = np.random.default_rng(99).normal(0.0, 0.02, int(6.0 * sr)).astype(np.float32)
    assert title_prosody.analyze_pcm(only_noise, cues[:2], sr=sr) is None


def test_prosody_reaches_only_reader_and_writer_and_daguo_glossary_reaches_cover_blind_read(tmp_path: Path) -> None:
    gloss = cover_blind_read.glossary(["圣诞节要买大果吃吗？", "不是大果，是苹果！"])
    assert "槟榔" in gloss and "大果" in gloss

    soft_pcm, cues = _soft_drowsy_clip_pcm()
    srt_lines = "\n\n".join(
        f"{i}\n{si.fmt_ts(float(c['start_s']))} --> {si.fmt_ts(float(c['end_s']))}\n{c['text']}"
        for i, c in enumerate(cues, 1)
    ) + "\n"
    ans = json.dumps(
        {
            "candidates": [
                {
                    "sells": "状态",
                    "landing": 1,
                    "pairing": "同一件事两边各说一面",
                    "title_body": "好困啊，再陪一会儿不要走啊好不好",
                    "cover_lines": ["好困啊…", "（小声）再陪一会儿"],
                    "on_stage": [channel.HOST],
                    "involved": [],
                    "support": "",
                    "why": "卖困倦软糯状态",
                }
            ],
            "order": [0],
        },
        ensure_ascii=False,
    )
    reading = dict(json.loads(READING))
    reading["landings"] = [
        {"quote": "好困啊我想睡了", "who": channel.HOST, "cues": [1], "why": "困倦软糯", "picked": True, "layer": 1}
    ]
    remote = FakeRemote()
    cpa = FakeCpa([ans], readings=json.dumps(reading, ensure_ascii=False))
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt_lines, encoding="utf-8")
    _write_wav(ctx.clip_dir / "cut/cut.wav", soft_pcm)

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert remote.scripts == []

    by_call = dict(zip(cpa.calls, cpa.prompts, strict=True))
    assert title_prosody.READING_HEAD in by_call["title-read-1"]
    assert title_prosody.WRITER_HEAD in by_call["title"]
    for cid, prompt in by_call.items():
        if cid.startswith(("cover-blind-read", "title-blind-read", "title-judge")):
            assert title_prosody.READING_HEAD not in prompt, cid
            assert title_prosody.WRITER_HEAD not in prompt, cid
            assert "全片整体声音轻柔偏低" not in prompt, cid


def test_unanchored_refusal_and_cross_panel_pronoun_collision_fall_back_past_three_blind_rejects(
    tmp_path: Path,
) -> None:
    host = channel.HOST
    srt_text = (
        "1\n00:00:00,000 --> 00:00:03,000\n这首外文歌名翻成了接地气戏称。\n\n"
        "2\n00:00:10,000 --> 00:00:12,000\n看你鼓鼓的真想轻轻戳一下\n\n"
        "3\n00:00:12,100 --> 00:00:15,000\n拒绝，我要是反戳一下你就倒了\n"
    )
    reading = {
        "main_line": f"{host}玩戏译梗并与弹幕互动",
        "landings": [
            {"quote": "看你鼓鼓的真想轻轻戳一下 拒绝，我要是反戳一下你就倒了", "who": "多人", "cues": [2, 3],
             "why": "弹幕想戳她，她假设反戳", "meme": "", "picked": True, "layer": 3},
            {"quote": "这首外文歌名翻成了接地气戏称。", "who": host, "cues": [1],
             "why": "开场巧妙戏译点题", "meme": "", "picked": False, "layer": 3},
        ],
        "who_is_who": [],
        "side_topics": [],
        "host_role": "主角",
        "host_role_why": "全片主线靠她自己的话撑着",
        "pairing": "互相解释",
        "topic_cues": [1],
        "answer_cues": [1],
        "unexplained": [],
    }
    self_contained_title = "学到了，原来这首外文歌名是这个接地气戏称的意思啊"
    writer_r0 = json.dumps(
        {
            "candidates": [
                {"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西",
                 "title_body": "看你鼓鼓的，明明是我想轻轻戳一下", "cover_lines": ["拒绝！", "我要是反戳一下", "你就倒了"],
                 "on_stage": [host], "involved": [], "support": "", "why": "互动1"},
                {"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西",
                 "title_body": "弹幕刚想轻轻戳一下，她反倒假设戳回去", "cover_lines": ["拒绝！", "我要是反戳一下", "你就倒了"],
                 "on_stage": [host], "involved": [], "support": "", "why": "同封面孪生项"},
                {"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西",
                 "title_body": "明明是我想戳一下，怎么变成你要戳我", "cover_lines": ["绝不答应", "我要是反戳过去"],
                 "on_stage": [host], "involved": [], "support": "", "why": "互动2"},
                {"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西",
                 "title_body": "我想戳你一下，你却假设反过来戳我", "cover_lines": ["那可否定", "反戳一下你就倒"],
                 "on_stage": [host], "involved": [], "support": "", "why": "互动3"},
                {"sells": "事", "landing": 2, "pairing": "同一件事两边各说一面",
                 "title_body": self_contained_title, "cover_lines": ["这首外文歌名", "居然翻成接地气戏称？"],
                 "on_stage": [host], "involved": [], "support": "", "why": "自成一段的戏译梗"},
            ],
            "order": [0, 1, 2, 3, 4],
        },
        ensure_ascii=False,
    )
    cbr_reject = json.dumps(
        {"readings": [{"index": 0, "what": False, "fun": False, "fun_words": "", "why": "句首孤立否定不知在拒绝什么"}]},
        ensure_ascii=False,
    )
    tbr_reject = json.dumps(
        {"readings": [{"index": 0, "understandable": False, "spoiled": False, "verdict": "REJECT",
                       "why": "封面与标题两个我分属不同角色"}]},
        ensure_ascii=False,
    )
    cbr_pass = json.dumps(
        {"readings": [{"index": 0, "what": True, "fun": True, "fun_words": "接地气戏称", "why": "单看清楚好笑"}]},
        ensure_ascii=False,
    )
    tbr_pass = json.dumps(
        {"readings": [{"index": 0, "understandable": True, "spoiled": False, "verdict": "PASS", "why": "戏译清楚"}]},
        ensure_ascii=False,
    )

    cpa = FakeCpa(
        [writer_r0],
        readings=json.dumps(reading, ensure_ascii=False),
        cover_blind_read=[cbr_reject, cbr_reject, cbr_reject, cbr_pass],
        blind_read=[tbr_reject, tbr_reject, tbr_reject, tbr_pass],
    )
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt_text, encoding="utf-8")

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【{host}】{self_contained_title}"
    assert picked[1] == ["这首外文歌名", "居然翻成接地气戏称？"]
    assert "title-regen-1" not in cpa.calls
    assert [c for c in cpa.calls if c.startswith("title-judge-") and c.endswith("-1")] == ["title-judge-r0c4-1"]


def test_prompts_and_code_contain_zero_hardcoded_sample_phrases() -> None:
    repo = Path(channel.__file__).resolve().parents[3]
    checked_files = (
        repo / "assets/manual_lane/prompts/cover_blind_read.md",
        repo / "assets/manual_lane/prompts/title_blind_read.md",
        repo / "assets/manual_lane/prompts/title_mainline.md",
        repo / "assets/manual_lane/prompts/title_understand.md",
        repo / "src/autoslice/manual_lane/title_prosody.py",
    )
    forbidden = (
        "坏大果", "圆鼓鼓", "一拳", "灰熊", "困困小李", "没睡好", "公务改期",
        "1367740", "527750", "252580", "508510", "809300",
    )
    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} leaked sample token {token!r}"


@settings(max_examples=25, deadline=None)
@given(
    f0_hz=st.floats(min_value=165.0, max_value=520.0, allow_nan=False, allow_infinity=False),
    gain=st.floats(min_value=0.04, max_value=0.35, allow_nan=False, allow_infinity=False),
    n_cues=st.integers(min_value=1, max_value=6),
    raw_text=st.text(alphabet="好困啊晚上好，。！？~ ", min_size=2, max_size=14),
)
def test_property_prosody_invariants_and_positive_scale_shift(
    f0_hz: float, gain: float, n_cues: int, raw_text: str
) -> None:
    lex_n = title_prosody._lexical_char_count(raw_text)
    assert 0 <= lex_n <= len(raw_text)

    sr = 16_000
    dur_each = 1.6
    total_s = n_cues * (dur_each + 0.35) + 0.5
    buf = np.zeros(int(total_s * sr), dtype=np.float32)
    cues: list[subtitle_track.TrackCue] = []
    for k in range(n_cues):
        s0 = 0.2 + k * (dur_each + 0.35)
        s1 = s0 + dur_each
        cues.append({"start_s": s0, "end_s": s1, "speaker": None, "text": raw_text or "测试词"})
        tone = _harmonic_tone(dur_each, f0_hz, gain * (2.0 if k == 0 else 1.0), high_harm=0.25, sr=sr)
        i0 = int(s0 * sr)
        buf[i0 : i0 + len(tone)] += tone

    res1 = title_prosody.analyze_pcm(buf, cues, sr=sr)
    res2 = title_prosody.analyze_pcm(buf * 1.35, cues, sr=sr)
    assert res1 is not None and res2 is not None
    assert len(res1.cues) <= title_prosody.MAX_CUE_HIGHLIGHTS
    assert [c.cue_number for c in res1.cues] == sorted({c.cue_number for c in res1.cues})
    assert abs(res1.f0_median_hz - res2.f0_median_hz) <= 2.0
    assert abs(res1.spectral_tilt_db - res2.spectral_tilt_db) <= 0.25

    with tempfile.TemporaryDirectory() as tmp:
        ctx = make_ctx(Path(tmp), remote=FakeRemote(), cpa=FakeCpa([]))
        wav_p = ctx.clip_dir / "cut/cut.wav"
        _write_wav(wav_p, buf, sr=sr)
        resolved = title_prosody.resolve_audio_source(ctx)
        assert resolved == wav_p
        decoded = title_prosody.decode_audio_16k(wav_p)
        assert decoded is not None and len(decoded) == len(buf)
        clip_res = title_prosody.for_clip(ctx, cues)
        assert clip_res is not None
        assert title_prosody.reading_block(clip_res).startswith(title_prosody.READING_HEAD)
        assert title_prosody.writer_block(clip_res).startswith(title_prosody.WRITER_HEAD)
