"""Unit and integration checks for pure-ASS 1v2 pill badges + 3-state secondary track."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import random
import re
from typing import Any

try:
    from hypothesis import given, settings, strategies as st
except ImportError:  # Deterministic multi-sample runner for minimal repo .venv without hypothesis
    def settings(*_a: Any, **_kw: Any):  # type: ignore[no-redef]
        return lambda fn: fn

    class _MiniStrategy:
        def __init__(self, sampler: Any) -> None:
            self._sampler = sampler

        def sample(self, rng: random.Random) -> Any:
            return self._sampler(rng)

        def map(self, fn: Any) -> _MiniStrategy:
            return _MiniStrategy(lambda r: fn(self._sampler(r)))

    class _FallbackSt:
        @staticmethod
        def integers(min_value: int = 0, max_value: int = 10) -> _MiniStrategy:
            return _MiniStrategy(lambda r: r.randint(min_value, max_value))

        @staticmethod
        def booleans() -> _MiniStrategy:
            return _MiniStrategy(lambda r: bool(r.getrandbits(1)))

        @staticmethod
        def sampled_from(seq: Any) -> _MiniStrategy:
            items = list(seq)
            return _MiniStrategy(lambda r: r.choice(items))

        @staticmethod
        def tuples(*elems: _MiniStrategy) -> _MiniStrategy:
            return _MiniStrategy(lambda r: tuple(e.sample(r) for e in elems))

        @staticmethod
        def lists(elem: _MiniStrategy, min_size: int = 0, max_size: int = 8) -> _MiniStrategy:
            return _MiniStrategy(lambda r: [elem.sample(r) for _ in range(r.randint(min_size, max_size))])

    st = _FallbackSt()  # type: ignore[assignment]

    def given(**kw_strats: Any):  # type: ignore[no-redef]
        def _wrap(fn: Any) -> Any:
            def _runner() -> None:
                rng = random.Random(20261224)
                for _ in range(30):
                    fn(**{k: v.sample(rng) for k, v in kw_strats.items()})

            _runner.__name__ = fn.__name__
            return _runner

        return _wrap

import src.autoslice.manual_lane.subtitle_visual_ass as sva
from src.autoslice.manual_lane.subtitle_visual_ass import (
    BOTTOM_ANCHOR_Y,
    PLAY_RES_X,
    PUSH_UP_SLIDE_MS,
    TRACK_GAP_Y,
    build_visual_ass,
    is_neutral_pill_outline,
    parse_ass_styles_and_dialogues,
    pill_palette_from_outline,
    short_pill_name,
    write_visual_ass_beside,
)


_HEADER = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 2\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: LDS,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST-sumi,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H001A90C8,&H00000000,0,0,0,0,100,100,0,0,1,7,2,2,60,60,40,1\n"
    "Style: GUEST-awa,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00644E9C,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def _pos_of(line: str) -> tuple[float, float]:
    m = re.search(r"\\pos\(([\d.]+),([\d.]+)\)", line)
    assert m is not None, line
    return float(m.group(1)), float(m.group(2))


def _move_of(line: str) -> tuple[float, float, float, float, int, int]:
    m = re.search(r"\\move\(([\d.]+),([\d.]+),([\d.]+),([\d.]+),(\d+),(\d+)\)", line)
    assert m is not None, line
    return (
        float(m.group(1)),
        float(m.group(2)),
        float(m.group(3)),
        float(m.group(4)),
        int(m.group(5)),
        int(m.group(6)),
    )


def test_obsolete_rapid_switch_constants_removed():
    assert not hasattr(sva, "RAPID_SWITCH_GAP_MS")
    assert not hasattr(sva, "PUSH_UP_HOLD_MS")


def test_short_pill_name_and_palette():
    assert short_pill_name("李豆沙") == "李豆沙"
    assert short_pill_name("礼墨Sumi") == "礼墨"
    assert short_pill_name("安晚awa") == "安晚"
    assert short_pill_name("南町Nightin") == "南町"

    gold = pill_palette_from_outline("&H001A90C8")
    assert gold.text_bgr == "&H0005131C"  # dark text on bright gold pill
    for outline in ("&H00BA520F", "&H00644E9C", "&H00566E49", "&H00203050"):
        assert pill_palette_from_outline(outline).text_bgr == "&H00FFFFFF"


def test_solo_clip_returns_none_and_removes_stale_burn_ass(tmp_path: Path):
    solo_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,第一句话\n"
        "Dialogue: 0,0:00:02.00,0:00:04.00,LDS,,0,0,0,,第二句话\n"
    )
    ass_path = tmp_path / "final.ass"
    stale = tmp_path / "final.burn.ass"
    ass_path.write_text(solo_ass, encoding="utf-8")
    stale.write_text("stale", encoding="utf-8")

    assert build_visual_ass(solo_ass, host_name="李豆沙") is None
    assert write_visual_ass_beside(ass_path, host_name="李豆沙") is None
    assert not stale.exists()


def test_case1_turn_taking_emits_zero_secondary_and_zero_move():
    for second_start in ("0:00:02.00", "0:00:02.30"):
        turn_ass = _HEADER + (
            "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,豆沙先说\n"
            f"Dialogue: 0,{second_start},0:00:04.00,GUEST-sumi,,0,0,0,,礼墨再说\n"
        )
        out = build_visual_ass(
            turn_ass,
            speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
            host_name="李豆沙",
        )
        assert out is not None
        lines = out.splitlines()
        sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
        assert len(sub_bodies) == 2
        assert not any("\\move(" in ln for ln in lines)
        assert not any("\\1a&H59&" in ln for ln in lines)
        assert not any("\\fad(" in ln for ln in lines)
        p4_lines = [ln for ln in lines if "\\p4}" in ln]
        assert len(p4_lines) == 4
        for p4 in p4_lines:
            assert "\\pos(0,0)" not in p4
            assert "\\p4}m " in p4


def test_case3_true_overlap_interruption_smooth_move_4_layers_pixel_locked():
    overlap_ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:02.80,GUEST-sumi,,0,0,0,,礼墨先说\n"
        "Dialogue: 0,0:00:02.20,0:00:04.50,GUEST-awa,,0,0,0,,安晚抢话\\N还是两行字\n"
        "Dialogue: 0,0:00:04.60,0:00:06.00,LDS,,0,0,0,,豆沙轮流接话\n"
    )
    out = build_visual_ass(
        overlap_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨", "GUEST-awa": "安晚"},
        host_name="李豆沙",
    )
    assert out is not None
    lines = out.splitlines()
    sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
    assert len(sub_bodies) == 4

    assert sub_bodies[0].startswith("Dialogue: 4,0:00:01.00,0:00:02.20,SubBody,")
    for prim in sub_bodies[:3]:
        assert "\\fs84" in prim
        x, y = _pos_of(prim)
        assert 36 <= x < PLAY_RES_X and y < BOTTOM_ANCHOR_Y

    sec_events = [ln for ln in lines if ",0:00:02.20,0:00:02.80," in ln]
    assert len(sec_events) == 4
    dys = []
    for ev in sec_events:
        x1, y1, x2, y2, t1, t2 = _move_of(ev)
        assert x1 == x2
        assert y2 < y1
        assert (t1, t2) == (0, PUSH_UP_SLIDE_MS)
        assert f"\\t(0,{PUSH_UP_SLIDE_MS}," in ev
        assert "\\fad(0," in ev
        dys.append(round(y2 - y1, 2))
    assert len(set(dys)) == 1

    _, awa_prim_cy = _pos_of(sub_bodies[1])
    _, sumi_from_cy, _, sumi_to_cy, _, _ = _move_of(sub_bodies[3])
    awa_box_h = 2.0 * (BOTTOM_ANCHOR_Y - awa_prim_cy)
    assert abs((sumi_from_cy - sumi_to_cy) - (awa_box_h + TRACK_GAP_Y)) < 0.25

    long_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:03.00,LDS,,0,0,0,,这是一句特别特别特别长长到快要超出全屏宽度的测试台词应该被适当压窄\n"
        "Dialogue: 0,0:00:03.00,0:00:05.00,GUEST,,0,0,0,,好\n"
    )
    long_out = build_visual_ass(long_ass, host_name="李豆沙")
    assert long_out is not None
    long_body = [ln for ln in long_out.splitlines() if ln.startswith("Dialogue: 4,")][0]
    assert "\\fscx" in long_body


def test_case2_side_remark_nested_and_explicit_tag_keep_main_rock_solid():
    nested_ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:05.00,LDS,,0,0,0,,李豆沙正在说一句很长的主句\n"
        "Dialogue: 0,0:00:02.00,0:00:03.20,GUEST-sumi,,0,0,0,,确实！\n"
    )
    out = build_visual_ass(
        nested_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
    )
    assert out is not None
    lines = out.splitlines()
    sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
    assert len(sub_bodies) == 2
    assert sub_bodies[0].startswith("Dialogue: 4,0:00:01.00,0:00:05.00,SubBody,")
    assert not any("\\move(" in ln for ln in lines)
    assert sub_bodies[1].startswith("Dialogue: 4,0:00:02.00,0:00:03.20,SubBody,")
    assert "\\fad(100,150)" in sub_bodies[1]
    assert "\\1a&H59&" in sub_bodies[1]
    _, main_cy = _pos_of(sub_bodies[0])
    _, remark_cy = _pos_of(sub_bodies[1])
    assert remark_cy < main_cy - 50

    tagged_ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:05.00,LDS,,0,0,0,,李豆沙主句\n"
        "Dialogue: 0,0:00:01.50,0:00:03.00,GUEST-awa,secondary,0,0,0,,（小声吐槽）\n"
    )
    out_tagged = build_visual_ass(
        tagged_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-awa": "安晚"},
        host_name="李豆沙",
    )
    assert out_tagged is not None
    tagged_bodies = [ln for ln in out_tagged.splitlines() if ln.startswith("Dialogue: 4,")]
    assert len(tagged_bodies) == 2
    assert tagged_bodies[0].startswith("Dialogue: 4,0:00:01.00,0:00:05.00,SubBody,")
    assert tagged_bodies[1].startswith("Dialogue: 4,0:00:01.50,0:00:03.00,SubBody,")
    assert "\\fad(100,150)" in tagged_bodies[1]
    assert "\\move(" not in out_tagged


def test_consecutive_interruptions_never_overlap_upper_secondary_slot():
    chain_ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:04.00,LDS,,0,0,0,,豆沙先开口\n"
        "Dialogue: 0,0:00:02.00,0:00:05.00,GUEST-sumi,,0,0,0,,礼墨中途抢话\n"
        "Dialogue: 0,0:00:02.60,0:00:06.00,GUEST-awa,,0,0,0,,安晚紧接着再抢\n"
    )
    out = build_visual_ass(
        chain_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨", "GUEST-awa": "安晚"},
        host_name="李豆沙",
    )
    assert out is not None
    _, parsed = parse_ass_styles_and_dialogues(out)
    sec_bodies = [d for d in parsed if d.layer == 4 and "\\1a&H59&" in d.text]
    assert len(sec_bodies) == 2
    assert sec_bodies[0].start_ms == 2000 and sec_bodies[0].end_ms == 2600
    assert sec_bodies[1].start_ms == 2600 and sec_bodies[1].end_ms == 5000
    assert sec_bodies[0].end_ms <= sec_bodies[1].start_ms


def test_burn_subtitles_and_render_ass_handle_burn_ass_seam(tmp_path: Path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[2]
    burn_helper = repo_root / "assets/manual_lane/remote/burn_subtitles.py"
    render_helper = repo_root / "assets/manual_lane/remote/render_ass.py"

    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", str(repo_root))
    b_spec = importlib.util.spec_from_file_location("burn_subtitles_test", burn_helper)
    b_mod = importlib.util.module_from_spec(b_spec)
    b_spec.loader.exec_module(b_mod)

    r_spec = importlib.util.spec_from_file_location("render_ass_test", render_helper)
    r_mod = importlib.util.module_from_spec(r_spec)
    r_spec.loader.exec_module(r_mod)

    ass = tmp_path / "final.ass"
    ass.write_text("base", encoding="utf-8")
    assert b_mod.effective_ass(ass) == ass
    burn_ass = tmp_path / "final.burn.ass"
    burn_ass.write_text("visual", encoding="utf-8")
    assert b_mod.effective_ass(ass) == burn_ass

    multi_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:01.00,LDS,,0,0,0,,你好\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,GUEST-sumi,,0,0,0,,世界\n"
    )
    visual = build_visual_ass(multi_ass, speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"})
    assert visual is not None
    partial_cjk = [(0x20, 0x7E), (0x4F60, 0x4F60), (0x597D, 0x597D), (0x4E16, 0x4E16), (0x754C, 0x754C), (0x674E, 0x674E), (0x8C46, 0x8C46), (0x6C99, 0x6C99), (0x793C, 0x793C)]
    assert r_mod.missing(visual, partial_cjk) == ["墨"]

    prev = tmp_path / ".prev.ass"
    prev.write_text("old", encoding="utf-8")
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(b"cut")
    mb = tmp_path / "main_burned.mp4"
    mb.write_bytes(b"mp4")
    assert b_mod.partial_reburn(cut, ass, None, mb, prev) == b_mod.EXIT_FALLBACK
    _, parsed = parse_ass_styles_and_dialogues(visual)
    assert len(parsed) >= 8


def test_unattributed_default_lines_never_trigger_solo_pills_or_receive_host_badge():
    solo_with_bgm = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,主播正常说话\n"
        "Dialogue: 0,0:00:02.50,0:00:05.00,Default,,0,0,0,,窗台上的小纸船正等着雨点排队\n"
    )
    assert build_visual_ass(solo_with_bgm, host_name="甲号Sample") is None

    multi_with_bgm = _HEADER.replace("Style: GUEST,", "Style: GUEST-demo,") + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,主播说话\n"
        "Dialogue: 0,0:00:02.20,0:00:04.00,GUEST-demo,,0,0,0,,嘉宾接话\n"
        "Dialogue: 0,0:00:05.00,0:00:07.00,Default,,0,0,0,,背景播放声无归属\n"
    )
    out = build_visual_ass(multi_with_bgm, speaker_names={"LDS": "甲号Sample", "GUEST-demo": "乙号"}, host_name="甲号Sample")
    assert out is not None
    pill_texts = [ln for ln in out.splitlines() if ",PillText," in ln]
    assert not any("0:00:05.00,0:00:07.00" in ln for ln in pill_texts)
    assert any("背景播放声无归属" in ln for ln in out.splitlines() if ",SubBody," in ln)


def test_solo_played_media_disables_pill_badges_while_keeping_live_collab_pills(tmp_path):
    played_song_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,好，放给你们听\n"
        "Dialogue: 0,0:00:02.50,0:00:06.00,GUEST,,0,0,0,,Let it go, let it go\n"
        "Dialogue: 0,0:00:06.50,0:00:08.50,LDS,,0,0,0,,好听吧\n"
    )
    ass_path = tmp_path / "final.ass"
    stale = tmp_path / "final.burn.ass"
    ass_path.write_text(played_song_ass, encoding="utf-8")
    stale.write_text("stale", encoding="utf-8")
    assert build_visual_ass(played_song_ass, host_name="李豆沙", pill_badges=False) is None
    assert write_visual_ass_beside(ass_path, host_name="李豆沙", pill_badges=False) is None
    assert not stale.exists()
    assert build_visual_ass(played_song_ass, host_name="李豆沙", pill_badges=True) is not None


def test_pill_palette_recovers_sage_green_and_blocks_near_black_blue_drift():
    sage = pill_palette_from_outline("&H00566E49")
    assert sage.fill_bgr != sva._DEFAULT_FALLBACK_FILL_BGR
    r, g, b = sva._bgr_to_rgb(sage.fill_bgr)
    assert g > r and g > b
    assert sage.text_bgr == "&H00FFFFFF"
    assert sva._contrast_ratio((r, g, b), (255, 255, 255)) >= sva._MIN_PILL_CONTRAST

    assert pill_palette_from_outline("&H00342218").fill_bgr == sva._DEFAULT_FALLBACK_FILL_BGR
    assert pill_palette_from_outline("&H003B0900").fill_bgr == sva._DEFAULT_FALLBACK_FILL_BGR


def test_added_side_remark_spanning_main_end_stays_untruncated_above_next_two_line_main():
    ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:03.00,LDS,,0,0,0,,第一条单行主句\n"
        "Dialogue: 0,0:00:02.85,0:00:04.20,GUEST-sumi,added,0,0,0,,跨主句尾部的补充副句\n"
        "Dialogue: 0,0:00:03.20,0:00:05.00,LDS,,0,0,0,,下一条主句第一行\\N下一条主句第二行\n"
    )
    out = build_visual_ass(
        ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
    )
    assert out is not None
    lines = out.splitlines()
    assert not any("\\move(" in ln for ln in lines)
    sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
    assert len(sub_bodies) == 3
    assert sub_bodies[0].startswith("Dialogue: 4,0:00:01.00,0:00:03.00,SubBody,")
    assert sub_bodies[1].startswith("Dialogue: 4,0:00:03.20,0:00:05.00,SubBody,")
    assert sub_bodies[2].startswith("Dialogue: 4,0:00:02.85,0:00:04.20,SubBody,")
    assert "\\fad(100,150)" in sub_bodies[2]

    _, main1_cy = _pos_of(sub_bodies[0])
    _, main2_cy = _pos_of(sub_bodies[1])
    _, sec_cy = _pos_of(sub_bodies[2])
    main1_top = BOTTOM_ANCHOR_Y - 2.0 * (BOTTOM_ANCHOR_Y - main1_cy)
    main2_top = BOTTOM_ANCHOR_Y - 2.0 * (BOTTOM_ANCHOR_Y - main2_cy)
    sec_box_h = 2.0 * (BOTTOM_ANCHOR_Y - main1_cy)
    sec_bottom = sec_cy + sec_box_h / 2.0
    assert sec_bottom <= min(main1_top, main2_top) - TRACK_GAP_Y + 0.25


def test_p0_2_g1_early_added_side_remark_never_hijacks_regular_primary():
    ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:03.50,GUEST-sumi,added,0,0,0,,早开口的副句\n"
        "Dialogue: 0,0:00:01.15,0:00:03.20,LDS,,0,0,0,,正规主句稳居底轨\n"
    )
    out = build_visual_ass(
        ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
    )
    assert out is not None
    sub_bodies = [ln for ln in out.splitlines() if ln.startswith("Dialogue: 4,")]
    assert len(sub_bodies) == 2
    prim = next(ln for ln in sub_bodies if "正规主句稳居底轨" in ln)
    sec = next(ln for ln in sub_bodies if "早开口的副句" in ln)
    # Regular primary stays 100% opaque on bottom track
    assert "\\1a&H59&" not in prim
    assert "\\fad(" not in prim
    _, prim_cy = _pos_of(prim)
    # Explicit added remark sits on upper secondary track with fade and translucency
    assert "\\1a&H59&" in sec
    assert "\\fad(100,150)" in sec
    _, sec_cy = _pos_of(sec)
    assert sec_cy < prim_cy - 50


def test_p0_2_g2_push_up_secondary_clears_subsequent_two_line_primary():
    ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:04.50,LDS,,0,0,0,,单行被推升主句\n"
        "Dialogue: 0,0:00:02.00,0:00:04.60,GUEST-sumi,,0,0,0,,单行抢话句\n"
        "Dialogue: 0,0:00:02.80,0:00:05.00,GUEST-sumi,,0,0,0,,第一行\\N第二行\n"
    )
    out = build_visual_ass(
        ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
    )
    assert out is not None
    sub_bodies = [ln for ln in out.splitlines() if ln.startswith("Dialogue: 4,")]
    two_line_prim = next(ln for ln in sub_bodies if "第一行\\N第二行" in ln)
    pushed_sec = next(ln for ln in sub_bodies if "单行被推升主句" in ln and "\\move(" in ln)
    _, two_line_cy = _pos_of(two_line_prim)
    two_line_top = BOTTOM_ANCHOR_Y - 2.0 * (BOTTOM_ANCHOR_Y - two_line_cy)
    _, from_cy, _, to_cy, _, _ = _move_of(pushed_sec)
    pushed_box_h = 2.0 * (BOTTOM_ANCHOR_Y - from_cy)
    pushed_bottom_y = to_cy + pushed_box_h / 2.0
    assert pushed_bottom_y <= two_line_top - TRACK_GAP_Y + 0.25


@settings(max_examples=120, deadline=None)
@given(r=st.integers(0, 255), g=st.integers(0, 255), b=st.integers(0, 255))
def test_prop_pill_palette_nonsingular_and_readable(r: int, g: int, b: int):
    bgr = sva._rgb_to_bgr((r, g, b))
    pal = pill_palette_from_outline(bgr)
    fill_rgb = sva._bgr_to_rgb(pal.fill_bgr)
    text_rgb = sva._bgr_to_rgb(pal.text_bgr)
    assert sva._contrast_ratio(fill_rgb, text_rgb) >= sva._MIN_PILL_CONTRAST
    if is_neutral_pill_outline((r, g, b)):
        assert pal.fill_bgr == sva._DEFAULT_FALLBACK_FILL_BGR
    else:
        c_in = (max(r, g, b) - min(r, g, b)) / 255.0
        c_fill = (max(fill_rgb) - min(fill_rgb)) / 255.0
        assert c_fill <= 2.0 * c_in + 2.0 / 255.0 + 1e-9


@settings(max_examples=100, deadline=None)
@given(r=st.integers(0, 255), g=st.integers(0, 255), b=st.integers(0, 255))
def test_prop_is_neutral_pill_outline_boundaries(r: int, g: int, b: int):
    neutral = is_neutral_pill_outline((r, g, b))
    assert isinstance(neutral, bool)
    if r == g == b or max(r, g, b) < 66:
        assert neutral is True
    if min(r, g, b) == 0 and max(r, g, b) == 255:
        assert neutral is False


@settings(max_examples=60, deadline=None)
@given(
    cues=st.lists(
        st.tuples(
            st.integers(0, 4000),
            st.integers(120, 2200),
            st.sampled_from(["LDS", "GUEST-sumi", "GUEST-awa"]),
            st.sampled_from(["", "added"]),
            st.sampled_from(["单行台词", "第一行\\N第二行"]),
        ),
        min_size=2,
        max_size=6,
    )
)
def test_prop_parse_and_build_visual_ass_zero_vertical_overlap(
    cues: list[tuple[int, int, str, str, str]],
):
    lines = [_HEADER]
    for start_ms, dur_ms, style, name, text in cues:
        ts = sva._format_ass_time_ms(start_ms)
        te = sva._format_ass_time_ms(start_ms + dur_ms)
        lines.append(f"Dialogue: 0,{ts},{te},{style},{name},0,0,0,,{text}\n")
    ass_text = "".join(lines)

    styles, dialogues = parse_ass_styles_and_dialogues(ass_text)
    assert "LDS" in styles
    assert all(d.end_ms > d.start_ms and bool(d.text) for d in dialogues)
    assert all(dialogues[i].start_ms <= dialogues[i + 1].start_ms for i in range(len(dialogues) - 1))

    assert build_visual_ass(ass_text, pill_badges=False) is None
    out = build_visual_ass(
        ass_text,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨", "GUEST-awa": "安晚"},
        host_name="李豆沙",
        pill_badges=True,
    )
    if out is None:
        return
    assert "[Events]" in out and ",SubBody," in out
    _, parsed_out = parse_ass_styles_and_dialogues(out)
    sub_bodies = [d for d in parsed_out if d.layer == 4]
    primaries: list[tuple[int, int, float]] = []
    secondaries: list[tuple[int, int, float]] = []
    for d in sub_bodies:
        is_sec = ("\\1a&H59&" in d.text) or ("\\move(" in d.text)
        if is_sec:
            if "\\move(" in d.text:
                _, from_cy, _, to_cy, _, _ = _move_of(d.text)
                box_h = 2.0 * (BOTTOM_ANCHOR_Y - from_cy)
                sec_bottom = to_cy + box_h / 2.0
            else:
                _, cy = _pos_of(d.text)
                is_two = "\\N" in d.text
                em = 84.0 * sva.ASS_EM_RATIO
                box_h = em + (em * sva._SUB_LINE_HEIGHT_RATIO if is_two else 0.0)
                box_h = max(float(round(84.0 * 0.70)), box_h)
                sec_bottom = cy + box_h / 2.0
            secondaries.append((d.start_ms, d.end_ms, sec_bottom))
        else:
            _, cy = _pos_of(d.text)
            prim_top = BOTTOM_ANCHOR_Y - 2.0 * (BOTTOM_ANCHOR_Y - cy)
            primaries.append((d.start_ms, d.end_ms, prim_top))

    for s_start, s_end, sec_bottom in secondaries:
        for p_start, p_end, prim_top in primaries:
            if max(s_start, p_start) < min(s_end, p_end):
                assert sec_bottom <= prim_top - TRACK_GAP_Y + 0.5


def test_cross_piece_seam_and_ineligible_overlap_never_triggers_push_up_or_nested_secondary():
    """Cross-piece overlaps and Default/suppressed-pill overlaps must trim primary cleanly with zero secondary."""
    seam_ass = _HEADER + (
        "Dialogue: 0,0:00:08.00,0:00:10.40,LDS,,0,0,0,,前一段尾句\n"
        "Dialogue: 0,0:00:10.00,0:00:12.50,GUEST,,0,0,0,,后一段开场连线\n"
        "Dialogue: 0,0:00:10.50,0:00:11.50,LDS,added,0,0,0,,同段显式副句\n"
        "Dialogue: 0,0:00:13.00,0:00:15.00,LDS,,0,0,0,,连线段内主播正常说\n"
        "Dialogue: 0,0:00:14.00,0:00:16.00,Default,,0,0,0,,背景播放无归属重叠\n"
    )
    out = build_visual_ass(
        seam_ass,
        host_name="李豆沙",
        default_guest_name="连线",
        piece_spans=[
            {"start_ms": 0, "end_ms": 10_000, "regime": "HOST_ONLY", "pill_badges": False, "default_guest_name": "连线"},
            {"start_ms": 10_000, "end_ms": 20_000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
        ],
    )
    assert out is not None
    lines = out.splitlines()
    # Cross-piece overlap (8.00-10.40 vs 10.00-12.50) and Default overlap (13.00-15.00 vs 14.00-16.00) emit ZERO \move push-up
    assert not any("\\move(" in ln for ln in lines)
    sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
    # Piece 0 cue trimmed cleanly at 10.00 on primary track with no pill badge
    assert any(ln.startswith("Dialogue: 4,0:00:08.00,0:00:10.00,SubBody,") and "前一段尾句" in ln for ln in sub_bodies)
    assert not any("0:00:08.00,0:00:10.00" in ln for ln in lines if ",PillText," in ln)
    # Piece 1 guest cue gets "连线" pill on primary track
    assert any("0:00:10.00,0:00:12.50" in ln and "连线" in ln for ln in lines if ",PillText," in ln)
    # Same-piece explicit added remark pairs with piece 1 primary as translucent upper secondary
    added_body = next(ln for ln in sub_bodies if "同段显式副句" in ln)
    assert "\\1a&H59&" in added_body and "\\fad(100,150)" in added_body
    # Default overlap trims previous primary at 14.00 without pushing up into secondary
    assert any(ln.startswith("Dialogue: 4,0:00:13.00,0:00:14.00,SubBody,") and "连线段内主播正常说" in ln for ln in sub_bodies)
    assert any(ln.startswith("Dialogue: 4,0:00:14.00,0:00:16.00,SubBody,") and "背景播放无归属重叠" in ln and "\\1a&H59&" not in ln for ln in sub_bodies)

    # Also test cross-piece overlap between TWO ACTIVE pieces (piece 0 LIVE_CALLIN vs piece 1 LINKED_COLLAB): still zero push-up!
    two_active_ass = _HEADER + (
        "Dialogue: 0,0:00:08.00,0:00:10.60,LDS,,0,0,0,,前段连线主播\n"
        "Dialogue: 0,0:00:10.00,0:00:13.00,GUEST-sumi,,0,0,0,,后段联动礼墨\n"
    )
    out2 = build_visual_ass(
        two_active_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
        piece_spans=[
            {"start_ms": 0, "end_ms": 10_000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
            {"start_ms": 10_000, "end_ms": 20_000, "regime": "LINKED_COLLAB", "pill_badges": True, "default_guest_name": "嘉宾"},
        ],
    )
    assert out2 is not None
    assert "\\move(" not in out2
    assert "\\1a&H59&" not in out2
    sub2 = [ln for ln in out2.splitlines() if ln.startswith("Dialogue: 4,")]
    assert any(ln.startswith("Dialogue: 4,0:00:08.00,0:00:10.00,SubBody,") and "前段连线主播" in ln for ln in sub2)

    # Explicit added remark belonging to piece 1 (9.60-11.00) must NOT pair as secondary with piece 0 primary (8.00-10.00)
    cross_added_ass = _HEADER + (
        "Dialogue: 0,0:00:08.00,0:00:10.00,LDS,,0,0,0,,前段连线主句\n"
        "Dialogue: 0,0:00:09.60,0:00:11.00,GUEST-sumi,added,0,0,0,,后段跨缝显式副句\n"
        "Dialogue: 0,0:00:12.00,0:00:14.00,GUEST-sumi,,0,0,0,,后段常规主句\n"
    )
    out3 = build_visual_ass(
        cross_added_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"},
        host_name="李豆沙",
        piece_spans=[
            {"start_ms": 0, "end_ms": 10_000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"},
            {"start_ms": 10_000, "end_ms": 20_000, "regime": "LINKED_COLLAB", "pill_badges": True, "default_guest_name": "嘉宾"},
        ],
    )
    assert out3 is not None
    assert "\\1a&H59&" not in out3 and "\\move(" not in out3
    _, parsed3 = parse_ass_styles_and_dialogues(out3)
    bodies3 = [d for d in parsed3 if d.layer == 4]
    assert len(bodies3) == 3
    # Primary intervals are strictly non-overlapping (piece 0 trimmed at 9.60)
    assert bodies3[0].end_ms <= bodies3[1].start_ms <= bodies3[1].end_ms <= bodies3[2].start_ms
